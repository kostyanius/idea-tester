"""Compare Gemini's spec of known videos with a hand-made answer (tests/golden.json). Prints the match score."""
import json, os
g = json.load(open('tests/golden.json')); tot = ok = 0
for vid, exp in g.items():
    p = f'ideas/{vid}.gemini.json'
    if not os.path.exists(p): print(vid, 'no gemini output yet'); continue
    sp = json.load(open(p))['strategies'][0]
    for k, v in exp.items():
        cur = sp
        for part in k.split('.'): cur = cur.get(part) if isinstance(cur, dict) else None
        tot += 1; ok += cur == v
        if cur != v: print(vid, k, 'expected', v, 'got', cur)
print(f'golden: {ok}/{tot} fields match')
