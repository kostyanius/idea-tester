"""idea-tester ingest v5: new videos of the channels in channels.txt -> Gemini (reads the YouTube link itself) -> ideas/<id>.json
Also: manual/*.txt (a pasted transcript, or a line with a YouTube link) -> ideas/.
env: GEMINI_API_KEY (required), YT_API_KEY (optional: full channel history; without it only the last 15 videos via RSS),
     GEMINI_MODEL (default gemini-2.5-flash), MAX_VIDEOS (per run, default 15)"""
import json, os, re, sys, time, functools, urllib.request, urllib.parse, xml.etree.ElementTree as ET

print = functools.partial(print, flush=True)
T0 = time.time(); BUDGET = int(os.environ.get('BUDGET_MIN', '25')) * 60
GK = os.environ.get('GEMINI_API_KEY', ''); YK = os.environ.get('YT_API_KEY', '')
MODELS = [m for m in [os.environ.get('GEMINI_MODEL', ''), 'gemini-3.5-flash', 'gemini-3.5-flash-lite', 'gemini-flash-latest'] if m]
MODEL = MODELS[0]; MAXV = int(os.environ.get('MAX_VIDEOS', '8'))
SEEN = 'state/seen.json'

def get(url, data=None, timeout=240):
    req = urllib.request.Request(url, data=json.dumps(data).encode() if data is not None else None,
                                 headers={'Content-Type': 'application/json', 'User-Agent': 'idea-tester'})
    with urllib.request.urlopen(req, timeout=timeout) as r: return r.read().decode()

def channel_id(ch):
    ch = ch.strip()
    if re.fullmatch(r'UC[\w-]{22}', ch): return ch
    handle = ch.split('youtube.com/')[-1].split('/')[0] if 'youtube.com/' in ch else ch
    handle = handle.lstrip('@')
    if YK:
        j = json.loads(get('https://www.googleapis.com/youtube/v3/channels?' + urllib.parse.urlencode({'part': 'id', 'forHandle': '@' + handle, 'key': YK})))
        if j.get('items'): return j['items'][0]['id']
    html = get(f'https://www.youtube.com/@{handle}')
    m = re.search(r'"(?:channelId|externalId)":"(UC[\w-]{22})"', html)
    return m.group(1) if m else None

def videos(cid):
    out = []
    if YK:
        up = 'UU' + cid[2:]; tok = ''
        while True:
            q = {'part': 'snippet', 'playlistId': up, 'maxResults': 50, 'key': YK}
            if tok: q['pageToken'] = tok
            j = json.loads(get('https://www.googleapis.com/youtube/v3/playlistItems?' + urllib.parse.urlencode(q)))
            out += [(i['snippet']['resourceId']['videoId'], i['snippet']['title']) for i in j.get('items', [])]
            tok = j.get('nextPageToken')
            if not tok: break
    else:
        x = ET.fromstring(get(f'https://www.youtube.com/feeds/videos.xml?channel_id={cid}'))
        ns = {'a': 'http://www.w3.org/2005/Atom', 'yt': 'http://www.youtube.com/xml/schemas/2015'}
        out = [(e.find('yt:videoId', ns).text, e.find('a:title', ns).text) for e in x.findall('a:entry', ns)]
    return out

PROMPT = """You are extracting TESTABLE trading rules from a trading video/transcript for an automatic backtester.
Output ONLY JSON: {"title": str, "summary_uk": "2-3 sentences in Ukrainian: the claimed edge and the claimed results",
"strategies": [spec, ...]}. Use this spec format exactly (unknown fields are ignored; keep to the listed types):
""" + open(os.path.join(os.path.dirname(os.path.abspath(__file__)), 'SPEC.md')).read() + """
Rules:
- One spec per distinct mechanical strategy (max 3). Translate futures to CFDs: NQ/MNQ->US100, ES/MES->US500, YM->US30, GC->XAUUSD.
  If the video gives no instrument, use ["US100","XAUUSD"].
- Fill discretionary parts with the closest mechanical choice the speaker describes and mention it in "name".
- testable=false (with why_not) when the core of the edge cannot be expressed with the listed setup/filter types
  (order flow, footprint, options, news, pattern 'feel', multi-day swing, crypto) - don't force it.
- If the video has no strategy at all (motivation, lifestyle, ads), return "strategies": [].
- In every spec add "rules_uk": the rules in plain Ukrainian as the speaker states them (entry, stop, target, filters),
  and "evidence": {"setup": "mm:ss short quote", "stop": "...", "target": "...", "filters": "..."} - where in the video
  each part is said. Write "not said" when you filled a part yourself.
"""

VERIFY = """You are checking another model's work. Below is a JSON spec that claims to encode the trading rules of this video.
Compare it with what the speaker actually says. Output ONLY JSON:
{"ok": true|false, "score": 0-10 (how faithfully the spec matches the stated rules), "issues": ["short issue in Ukrainian", ...]}
Flag: wrong session times or timezone, wrong direction (with vs fade), wrong stop/target, invented filters,
missed filters the speaker insists on, wrong instrument. SPEC:
"""

def gemini(parts):
    body = {'contents': [{'parts': parts}], 'generationConfig': {'responseMimeType': 'application/json', 'temperature': 0.2,
            'mediaResolution': 'MEDIA_RESOLUTION_LOW'}}
    url = f'https://generativelanguage.googleapis.com/v1beta/models/{MODEL}:generateContent?key={GK}'
    if time.time() - T0 > BUDGET: print('time budget used, the rest next run'); raise SystemExit(0)
    for att in range(4):
        try:
            t1 = time.time(); j = json.loads(get(url, body)); print(f'  gemini {MODEL} {time.time() - t1:.0f} s')
            txt = ''.join(p.get('text', '') for p in j['candidates'][0]['content']['parts'])
            return json.loads(txt[txt.find('{'):txt.rfind('}') + 1])
        except urllib.error.HTTPError as e:
            msg = e.read().decode()[:300]
            if e.code in (404, 429) and MODEL in MODELS and MODELS.index(MODEL) + 1 < len(MODELS):
                globals()['MODEL'] = MODELS[MODELS.index(MODEL) + 1]; print(f'{MODELS[MODELS.index(MODEL) - 1]}: http {e.code}, trying', MODEL)
                url = f'https://generativelanguage.googleapis.com/v1beta/models/{MODEL}:generateContent?key={GK}'; continue
            if e.code == 429: print('gemini quota used on every model, the rest next run'); raise SystemExit(0)
            print('gemini http', e.code, msg); time.sleep(10)
        except Exception as e:
            print('gemini error', e); time.sleep(10)
    return None

def verify(media_parts, doc):
    if not doc or not doc.get('strategies'): return doc
    v = gemini(media_parts + [{'text': VERIFY + json.dumps(doc['strategies'], ensure_ascii=False)}])
    if v: doc['check'] = v
    return doc

def save(vid, src, doc):
    doc['source'] = src; os.makedirs('ideas', exist_ok=True)
    json.dump(doc, open(f'ideas/{vid}.json', 'w'), ensure_ascii=False, indent=1)
    print('idea', vid, doc.get('title'), len(doc.get('strategies', [])), 'strategies')

def main():
    if not GK: print('GEMINI_API_KEY is not set'); return
    os.makedirs('state', exist_ok=True)
    seen = json.load(open(SEEN)) if os.path.exists(SEEN) else {}
    done = 0
    # manual inputs first
    for f in sorted(x for x in os.listdir('manual') if not x.startswith('.')) if os.path.isdir('manual') else []:
        p = os.path.join('manual', f); txt = open(p, encoding='utf-8').read()
        m = re.search(r'(?:v=|youtu\.be/)([\w-]{11})', txt); vid = m.group(1) if m else re.sub(r'\W', '_', f)[:40]
        if (vid in seen and 'golden' not in txt) or done >= MAXV or os.path.exists(f'ideas/{vid}.gemini.json'): continue
        parts = [{'text': PROMPT}]
        if len(txt) < 300 and m: parts.insert(0, {'file_data': {'file_uri': f'https://www.youtube.com/watch?v={vid}'}})
        else: parts.append({'text': 'TRANSCRIPT:\n' + txt[:200000]})
        doc = gemini(parts)
        if doc is None: continue
        seen[vid] = 'manual'
        doc = verify([p for p in parts if 'text' not in p] or [{'text': 'TRANSCRIPT:\n' + txt[:200000]}], doc)
        if doc is not None:
            if 'golden' in txt: json.dump(doc, open(f'ideas/{vid}.gemini.json', 'w'), ensure_ascii=False, indent=1)
            else: save(vid, f'https://www.youtube.com/watch?v={vid}' if m else f, doc)
            done += 1
        json.dump(seen, open(SEEN, 'w'))
    for ch in [l.strip() for l in open('channels.txt') if l.strip() and not l.startswith('#')] if os.path.exists('channels.txt') else []:
        try: cid = channel_id(ch)
        except Exception as e: print('channel', ch, e); continue
        if not cid: print('channel not found', ch); continue
        try: vs = videos(cid)
        except Exception as e: print('videos', ch, e); continue
        print(ch, cid, len(vs), 'videos')
        for vid, title in vs:
            if vid in seen: continue
            if done >= MAXV: break
            url = f'https://www.youtube.com/watch?v={vid}'; print('video', vid, title)
            doc = gemini([{'file_data': {'file_uri': url}}, {'text': PROMPT}])
            doc = verify([{'file_data': {'file_uri': url}}], doc)
            if doc is None: continue
            seen[vid] = ch
            if True:
                doc.setdefault('title', title); save(vid, url, doc); done += 1
            json.dump(seen, open(SEEN, 'w'))
    print('processed', done, 'model', MODEL)

if __name__ == '__main__':
    main()
