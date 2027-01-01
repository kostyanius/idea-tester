"""Test every ideas/*.json that has no results/ file yet and post the summaries to Discord (DISCORD_WEBHOOK)."""
import os, json, urllib.request, tester

def post(text):
    hook = os.environ.get('DISCORD_WEBHOOK')
    if not hook: return
    for i in range(0, len(text), 1900):
        req = urllib.request.Request(hook, data=json.dumps({'content': text[i:i + 1900]}).encode(),
                                     headers={'Content-Type': 'application/json', 'User-Agent': 'idea-tester'})
        try: urllib.request.urlopen(req, timeout=30)
        except Exception as e: print('discord', e)

new = [f for f in sorted(os.listdir('ideas')) if f.endswith('.json') and not f.endswith('.gemini.json') and not os.path.exists(os.path.join('results', f))]
for f in new:
    doc = json.load(open(os.path.join('ideas', f)))
    if not doc.get('strategies'):
        os.makedirs('results', exist_ok=True); json.dump({'empty': True}, open(os.path.join('results', f), 'w')); continue
    s = tester.test_file(os.path.join('ideas', f)); print(s + '\n')
    # what the tester can't do yet: collected, so the most frequent gaps get added first
    why = [x.get('why_not', '') for x in doc['strategies'] if not x.get('testable', True)]
    if why:
        os.makedirs('state', exist_ok=True)
        with open('state/untestable.log', 'a', encoding='utf-8') as fh:
            for w in why: fh.write(f"{f[:-5]}\t{w}\n")
    post('🧪 ' + s)
print('tested', len(new))
