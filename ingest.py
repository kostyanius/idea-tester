"""idea-tester ingest v12: new videos of the channels in channels.txt -> Gemini Flash-Lite transcribes the video (link, no download)
-> transcripts/<id>.txt -> Gemini Flash extracts the rules from the TEXT and checks them -> ideas/<id>.json.
Transcripts are kept in the Actions cache (not in the public repo), so re-extracting later costs only text. manual/*.txt: a transcript, or a line with a link.
env: GEMINI_API_KEY (required), YT_API_KEY (optional: full channel history; else the last 15 videos via RSS),
     MAX_VIDEOS (per run, default 8), BUDGET_MIN (default 25)"""
import json, os, re, sys, time, functools, urllib.request, urllib.parse, xml.etree.ElementTree as ET

print = functools.partial(print, flush=True)
T0 = time.time(); BUDGET = int(os.environ.get('BUDGET_MIN', '25')) * 60
GK = os.environ.get('GEMINI_API_KEY', ''); YK = os.environ.get('YT_API_KEY', '')
# transcription: the cheap models (more quota); the rules: Flash only - no silent downgrade, wait for quota instead
ROLES = {'tr': ['gemini-3.5-flash-lite', 'gemini-flash-lite-latest', 'gemini-3.5-flash'],
         'rules': ['gemini-3.5-flash', 'gemini-flash-latest']}
CUR = {k: 0 for k in ROLES}
MAXV = int(os.environ.get('MAX_VIDEOS', '8'))
SEEN = 'state/seen.json'
# (v8) a hard cap on Gemini calls per UTC day, whatever the quota or the billing says - a safety net against a surprise bill
DAILY_MAX = int(os.environ.get('GEMINI_DAILY_MAX', '150')); USAGE = 'state/usage.json'
def _usage():
    u = json.load(open(USAGE)) if os.path.exists(USAGE) else {}
    d = time.strftime('%Y-%m-%d', time.gmtime()); return u, d

def get(url, data=None, timeout=240):
    req = urllib.request.Request(url, data=json.dumps(data).encode() if data is not None else None,
                                 headers={'Content-Type': 'application/json', 'User-Agent': 'idea-tester'})
    with urllib.request.urlopen(req, timeout=timeout) as r: return r.read().decode()

def yt(url):  # YouTube Data API call; on an error the reason goes to the log and None comes back (RSS is used then)
    try: return json.loads(get(url))
    except urllib.error.HTTPError as e:
        try: why = json.loads(e.read().decode())['error']['message']
        except Exception: why = str(e)
        print('  YouTube API error:', e.code, why[:200]); return None

def channel_id(ch):
    ch = ch.strip()
    if re.fullmatch(r'UC[\w-]{22}', ch): return ch
    handle = ch.split('youtube.com/')[-1].split('/')[0] if 'youtube.com/' in ch else ch
    handle = handle.lstrip('@')
    if YK:
        j = yt('https://www.googleapis.com/youtube/v3/channels?' + urllib.parse.urlencode({'part': 'id', 'forHandle': '@' + handle, 'key': YK}))
        if j and j.get('items'): return j['items'][0]['id']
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
            j = yt('https://www.googleapis.com/youtube/v3/playlistItems?' + urllib.parse.urlencode(q))
            if j is None: out = []; break
            out += [(i['snippet']['resourceId']['videoId'], i['snippet']['title'], i['snippet'].get('description', '')) for i in j.get('items', [])]
            tok = j.get('nextPageToken')
            if not tok: break
    if not out:
        x = ET.fromstring(get(f'https://www.youtube.com/feeds/videos.xml?channel_id={cid}'))
        ns = {'a': 'http://www.w3.org/2005/Atom', 'yt': 'http://www.youtube.com/xml/schemas/2015', 'm': 'http://search.yahoo.com/mrss/'}
        out = [(e.find('yt:videoId', ns).text, e.find('a:title', ns).text, (e.find('.//m:description', ns).text or '') if e.find('.//m:description', ns) is not None else '') for e in x.findall('a:entry', ns)]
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
- The evidence timestamps come from the transcript's [mm:ss] marks.
- In every spec add "rules_uk": the rules in plain Ukrainian as the speaker states them (entry, stop, target, filters),
  and "evidence": {"setup": "mm:ss short quote", "stop": "...", "target": "...", "filters": "..."} - where in the video
  each part is said. Write "not said" when you filled a part yourself.
"""

VERIFY = """You are checking another model's work. Below is a JSON spec that claims to encode the trading rules of the video whose transcript follows it.
Compare it with what the speaker actually says. Output ONLY JSON:
{"ok": true|false, "score": 0-10 (how faithfully the spec matches the stated rules), "issues": ["short issue in Ukrainian", ...]}
Flag: wrong session times or timezone, wrong direction (with vs fade), wrong stop/target, invented filters,
missed filters the speaker insists on, wrong instrument. SPEC:
"""

class Quota(Exception): pass

def gemini(role, parts, as_json=True):
    if time.time() - T0 > BUDGET: print('time budget used, the rest next run'); raise SystemExit(0)
    cfg = {'temperature': 0.2, 'mediaResolution': 'MEDIA_RESOLUTION_LOW'}
    if as_json: cfg['responseMimeType'] = 'application/json'
    body = {'contents': [{'parts': parts}], 'generationConfig': cfg}
    for att in range(5):
        if CUR[role] >= len(ROLES[role]): raise Quota(role)
        u, d = _usage()
        if u.get(d, 0) >= DAILY_MAX: print(f'daily cap of {DAILY_MAX} Gemini calls reached'); raise Quota('daily cap')
        u = {d: u.get(d, 0) + 1}; os.makedirs('state', exist_ok=True); json.dump(u, open(USAGE, 'w'))
        model = ROLES[role][CUR[role]]
        url = f'https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent?key={GK}'
        try:
            t1 = time.time(); j = json.loads(get(url, body, timeout=420 if role == 'rules' else 240))
            u = j.get('usageMetadata', {})
            print(f'  {role} {model} {time.time() - t1:.0f} s, {u.get("promptTokenCount", "?")} tokens in')
            txt = ''.join(p.get('text', '') for p in j['candidates'][0]['content']['parts'])
            return json.loads(txt[txt.find('{'):txt.rfind('}') + 1]) if as_json else txt
        except urllib.error.HTTPError as e:
            msg = e.read().decode()[:200]
            if e.code in (404, 429) or (e.code == 503 and role == 'tr'): print(f'  {model}: http {e.code}'); CUR[role] += 1; continue
            print('  gemini http', e.code, msg); time.sleep(30 if e.code == 503 else 10)
        except Exception as e:
            print('  gemini error', e); time.sleep(10)
    return None

TRANSCRIBE = """Transcribe this trading video in its original language with [mm:ss] timestamps every few sentences.
Keep every number, time, level, ratio and rule exactly as said. When the speaker points at the chart, add a short
[chart: what is shown] note (e.g. [chart: 5m NQ, candle closes above the 10:30 high]). Skip ads and intros in one line:
[ad]. Output plain text only."""

def transcript(vid):
    p = f'transcripts/{vid}.txt'
    if os.path.exists(p): return open(p, encoding='utf-8').read()
    t = gemini('tr', [{'file_data': {'file_uri': f'https://www.youtube.com/watch?v={vid}'}}, {'text': TRANSCRIBE}], as_json=False)
    if t and len(t) > 200:
        os.makedirs('transcripts', exist_ok=True); open(p, 'w', encoding='utf-8').write(t); return t
    return None

KEYS = ['setup.type', 'setup.range', 'setup.level', 'setup.confirm', 'setup.direction', 'tf', 'stop.type', 'target.type', 'target.v', 'entry_window']
def _get(sp, k):
    for part in k.split('.'): sp = sp.get(part) if isinstance(sp, dict) else None
    return sp

SECOND = '''
This is a SECOND, INDEPENDENT reading: another model has already extracted rules from the same transcript and you must not
assume its choices. Re-read the speaker's exact words for the entry, stop, target, session times, direction and filters.
Where the speaker is ambiguous, pick the OTHER plausible mechanical interpretation than the most obvious one.'''

def extract(txt):
    doc = gemini('rules', [{'text': PROMPT + '\nTRANSCRIPT:\n' + txt[:200000]}])
    # (v9) a second independent reading: both get tested; how much they agree shows how clear the rules are
    if doc and doc.get('strategies'):
        d2 = gemini('rules', [{'text': PROMPT + SECOND + '\nTRANSCRIPT:\n' + txt[:200000]}])
        s1 = [x for x in doc['strategies'] if x.get('testable', True)]
        for x in doc['strategies']: x['reading'] = 1
        if d2 and d2.get('strategies'):
            s2 = [x for x in d2['strategies'] if x.get('testable', True)]
            if s1 and s2:
                diff = [k for k in KEYS if _get(s1[0], k) != _get(s2[0], k)]
                doc['agree'] = {'same': len(KEYS) - len(diff), 'of': len(KEYS), 'diff': diff}
            for x in d2['strategies']:
                sig = json.dumps({k: _get(x, k) for k in KEYS} | {'f': x.get('filters')}, sort_keys=True)
                if any(sig == json.dumps({k: _get(y, k) for k in KEYS} | {'f': y.get('filters')}, sort_keys=True) for y in doc['strategies']): continue
                x['reading'] = 2; x['name'] = (x.get('name') or '') + ' (2-ге прочитання)'; doc['strategies'].append(x)
    if doc and doc.get('strategies'):
        v = gemini('rules', [{'text': VERIFY + json.dumps(doc['strategies'], ensure_ascii=False) + '\nTRANSCRIPT:\n' + txt[:200000]}])
        if v: doc['check'] = v
    if doc is not None: doc['models'] = {k: ROLES[k][min(CUR[k], len(ROLES[k]) - 1)] for k in ROLES}
    return doc

TRIAGE = """Classify this trading YouTube video by its title and description only. Output ONLY JSON:
{"category": "mechanical" | "orderflow" | "dom" | "no_rules", "reason": "a few words"}
- mechanical: it likely explains a strategy with rules on price, time, levels, indicators, VWAP, ranges, sessions,
  statistics (also interviews or live sessions where such a strategy is explained) - testable on candles
- orderflow: the edge is delta, footprint, cumulative delta, aggressive buyers/sellers, tape reading
- dom: the edge is the order book: Bookmap, DOM, liquidity heatmap, resting orders, iceberg, spoofing
- no_rules: motivation, lifestyle, news, history, parody, prop-firm ads, psychology, no strategy
When unsure between mechanical and another category, answer mechanical."""
LATER = 'state/later.json'

def triage(title, desc):
    r = gemini('tr', [{'text': TRIAGE + f'\nTITLE: {title}\nDESCRIPTION: {desc[:3000]}'}])
    return (r or {}).get('category', 'mechanical'), (r or {}).get('reason', '')

def save(vid, src, doc):
    doc['source'] = src; os.makedirs('ideas', exist_ok=True)
    json.dump(doc, open(f'ideas/{vid}.json', 'w'), ensure_ascii=False, indent=1)
    print('idea', vid, doc.get('title'), len(doc.get('strategies', [])), 'strategies')

def main():
    if not GK: print('GEMINI_API_KEY is not set'); return
    os.makedirs('state', exist_ok=True)
    seen = json.load(open(SEEN)) if os.path.exists(SEEN) else {}
    done = 0
    def one(vid, src, title=None, text=None, golden=False):
        nonlocal done
        txt = text or transcript(vid)
        if not txt: print('  no transcript', vid); return
        doc = extract(txt)
        if doc is None: return
        if title: doc.setdefault('title', title)
        if golden: json.dump(doc, open(f'ideas/{vid}.gemini.json', 'w'), ensure_ascii=False, indent=1)
        else: save(vid, src, doc)
        seen[vid] = src; json.dump(seen, open(SEEN, 'w')); done += 1
    try:
        for f in sorted(x for x in os.listdir('manual') if not x.startswith('.')) if os.path.isdir('manual') else []:
            txt = open(os.path.join('manual', f), encoding='utf-8').read()
            m = re.search(r'(?:v=|youtu\.be/)([\w-]{11})', txt); vid = m.group(1) if m else re.sub(r'\W', '_', f)[:40]
            golden = 'golden' in txt
            if done >= MAXV or (golden and os.path.exists(f'ideas/{vid}.gemini.json')) or (not golden and vid in seen): continue
            print('manual', f)
            one(vid, f'https://www.youtube.com/watch?v={vid}' if m else f, text=None if (m and len(txt) < 300) else txt, golden=golden)
        for ch in [l.strip() for l in open('channels.txt') if l.strip() and not l.startswith('#')] if os.path.exists('channels.txt') else []:
            try: cid = channel_id(ch); vs = videos(cid) if cid else []
            except Exception as e: print('channel', ch, e); continue
            print(ch, cid, len(vs), 'videos,', sum(v[0] in seen for v in vs), 'done')
            later = json.load(open(LATER)) if os.path.exists(LATER) else {}
            for vid, title, desc in vs:
                if vid in seen or vid in later: continue
                if done >= MAXV: break
                cat, why = triage(title, desc)
                if cat != 'mechanical':
                    # (v11) order flow / order book / no rules: no transcript, no Flash; kept to come back to when the data exists
                    print('skip', vid, cat, '-', title, '|', why)
                    later[vid] = {'title': title, 'category': cat, 'reason': why, 'channel': ch}
                    json.dump(later, open(LATER, 'w'), ensure_ascii=False, indent=1); continue
                print('video', vid, title)
                one(vid, f'https://www.youtube.com/watch?v={vid}', title=title)
    except Quota as q:
        print(f'gemini quota used up ({q}), the rest next run')
    write_later()
    print('processed', done)

def write_later():
    # (v12) the skipped videos as a page to read on GitHub: grouped, with links, to watch when an order flow feed exists
    if not os.path.exists(LATER): return
    later = json.load(open(LATER))
    names = {'orderflow': 'Ордерфлоу: дельта / footprint (тестоване, коли буде фід угод зі стороною агресора)',
             'dom': 'Стакан / ліквідність: Bookmap, DOM, теплова карта (потрібна історія стакану)',
             'no_rules': 'Без правил: мотивація, реклама, історія, пародії'}
    out = ['# Відкладені відео', '', 'Сюди потрапляють відео, які не можна перевірити на свічках. Квоту на них не витрачено.',
           'Щоб повернути категорію в чергу, видали її записи з state/later.json.', '']
    for cat in ('orderflow', 'dom', 'no_rules'):
        items = [(v, x) for v, x in later.items() if x.get('category') == cat]
        if not items: continue
        out += [f'## {names[cat]} — {len(items)}', '']
        out += [f"- [{x.get('title', v)}](https://www.youtube.com/watch?v={v}) — {x.get('reason', '')}" for v, x in items]
        out.append('')
    open('LATER.md', 'w', encoding='utf-8').write('\n'.join(out))

if __name__ == '__main__':
    main()
