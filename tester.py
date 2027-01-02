"""idea-tester tester v4: runs a strategy spec (JSON, see SPEC.md) on the minute data in data/*.parquet.
usage: python tester.py ideas/<file>.json [...]   -> results/<file>.json + a markdown summary on stdout"""
import json, sys, os, math
import numpy as np, pandas as pd

COST = {'US100': 1.5, 'US30': 2.5, 'US500': 0.5, 'XAUUSD': 0.35}      # spread + commission, price units
_cache = {}

def hm(s):
    h, m = s.split(':'); return int(h) * 60 + int(m)

def load(sym, tz):
    k = (sym, tz)
    if k not in _cache:
        d = pd.read_parquet(os.path.join(os.path.dirname(__file__), 'data', f'{sym}.parquet'))
        t = pd.to_datetime(d.timestamp, unit='ms', utc=True).dt.tz_convert(tz)
        d['day'] = t.dt.date.values; d['m'] = (t.dt.hour * 60 + t.dt.minute).values
        _cache[k] = d
    return _cache[k]

def ema(x, n):
    a = 2 / (n + 1); out = np.empty(len(x)); v = x[0]
    for i, xi in enumerate(x): v = a * xi + (1 - a) * v; out[i] = v
    return out

def bars(g, tf):  # minute rows of one day -> tf bars (o,h,l,c,m_start)
    k = g.m.values // tf
    b = g.groupby(k).agg(o=('open', 'first'), h=('high', 'max'), l=('low', 'min'), c=('close', 'last'), m=('m', 'first'))
    return b.reset_index(drop=True)

from types import SimpleNamespace as NS
_prep = {}
def prep(sym, tz, tf, s0, s1):  # the per-day arrays are the same for every variant of a spec: built once
    k = (sym, tz, tf, s0, s1)
    if k in _prep: return _prep[k]
    d = load(sym, tz); out = []; eve = None
    hasv = 'volume' in d.columns
    for day, g in d.groupby('day', sort=True):
        sess = g[(g.m >= s0) & (g.m < s1)]
        pre = g[g.m < s0]; on = pd.concat([eve, pre]) if eve is not None else pre   # overnight: 18:00 the day before -> session open
        eve = g[g.m >= 1080]
        if len(sess) < (s1 - s0) * 0.6: out.append((day, g, sess if len(sess) else None, None)); continue
        bb = bars(sess, tf)
        b = NS(o=bb.o.values, h=bb.h.values, l=bb.l.values, c=bb.c.values, m=bb.m.values)
        tp = (sess.high.values + sess.low.values + sess.close.values) / 3
        v = np.clip(sess.volume.values, 1e-9, None) if hasv else np.ones(len(tp))     # (v4) real volume VWAPs when the data has volume
        otp = ((on.high + on.low + on.close) / 3).values if len(on) else np.array([])
        ov = (np.clip(on.volume.values, 1e-9, None) if hasv else np.ones(len(otp))) if len(on) else np.array([])
        x = NS(b=b, one=sess[['m', 'high', 'low', 'close']].values, vw_m=sess.m.values,
               vw=np.cumsum(tp * v) / np.cumsum(v),
               ovw=((otp * ov).sum() + np.cumsum(tp * v)) / (ov.sum() + np.cumsum(v)),
               atr=(bb.h - bb.l).rolling(14, min_periods=3).mean().values, pre=pre, open=sess.open.iloc[0])
        out.append((day, g, sess, x))
    _prep[k] = out; return out

def run(spec, sym):
    tz = spec.get('tz', 'America/New_York'); tf = int(spec.get('tf', 5))
    s0, s1 = map(hm, spec.get('session', ['09:30', '16:00']))
    e0, e1 = map(hm, spec.get('entry_window', spec.get('session', ['09:30', '16:00'])))
    xt = hm(spec['exit_time']) if spec.get('exit_time') else s1 - 1
    st, stp, tg = spec['setup'], spec.get('stop', {'type': 'swing', 'bars': 3}), spec.get('target', {'type': 'eod'})
    filt = spec.get('filters', []); maxd = int(spec.get('max_trades_day', 1)); saw = spec.get('stop_after_win', True)
    be = spec.get('breakeven_at_r')
    cost = COST.get(sym, 0)
    trades = []
    prev = None
    emaN = next((f.get('len', 200) for f in filt if f['type'] == 'trend_ema'), None)
    ema_state = None
    for day, g, sess, X in prep(sym, tz, tf, s0, s1):
        if X is None:
            if len(g): prev = (g, sess)
            continue
        b, one, pre = X.b, X.one, X.pre
        vw_min, vw_m = X.vw, X.vw_m
        def vwap_at(m):
            i = np.searchsorted(vw_m, m, side='right') - 1; return vw_min[max(i, 0)]
        def ovwap_at(m):
            i = np.searchsorted(vw_m, m, side='right') - 1; return X.ovw[max(i, 0)]
        emas = None
        if emaN:
            c = b.c; a = 2 / (emaN + 1); v = c[0] if ema_state is None else ema_state; emas = []
            for xx in c: v = a * xx + (1 - a) * v; emas.append(v)
            ema_state = v; emas = np.array(emas)
        atr = X.atr
        # levels
        R = H = L = None
        if st['type'] == 'range_break':
            r0, r1 = map(hm, st['range']); rg = g[(g.m >= r0) & (g.m < r1)]
            if len(rg) < (r1 - r0) * 0.6: prev = (g, sess); continue
            H, L = rg.high.max(), rg.low.min(); R = H - L
        elif st['type'] == 'level_break':
            lv = st.get('level', 'pdh_pdl')
            if lv == 'pdh_pdl':
                if prev is None or prev[1] is None: prev = (g, sess); continue
                H, L = prev[1].high.max(), prev[1].low.min()
            elif lv == 'onh_onl':
                if len(pre) < 30: prev = (g, sess); continue
                H, L = pre.high.max(), pre.low.min()
            elif lv == 'prev_close':
                if prev is None or prev[1] is None: prev = (g, sess); continue
                H = L = prev[1].close.iloc[-1]
            R = H - L if H != L else None
        open_px = X.open
        pclose = prev[1].close.iloc[-1] if prev and prev[1] is not None else None
        rng_pct = (R / H * 100) if R else None
        # day-level filters
        ok = True
        for f in filt:
            if f['type'] == 'range_pct' and rng_pct is not None:
                ok &= f.get('min', 0) <= rng_pct <= f.get('max', 99)
            if f['type'] == 'weekday':
                ok &= pd.Timestamp(day).isoweekday() in f['days']
            if f['type'] == 'gap_pct' and pclose:
                gp = (open_px - pclose) / pclose * 100
                ok &= f.get('min', -99) <= gp <= f.get('max', 99)
        prev = (g, sess)
        if not ok: continue
        n = 0; won = False
        for i in range(1, len(b.c)):
            m = int(b.m[i]); mc = m + tf          # bar closes at mc
            if mc < e0 or mc > e1 or mc >= xt: continue
            c, pc = b.c[i], b.c[i - 1]
            dr = 0
            T = st['type']; conf = st.get('confirm', 'close')
            if T in ('range_break', 'level_break'):
                if H is None: break
                hi_, lo_ = (b.h[i], b.l[i]) if conf == 'wick' else (c, c)
                if hi_ > H and pc <= H: dr = 1
                elif lo_ < L and pc >= L: dr = -1
            elif T == 'ma_cross':
                cs = b.c[:i + 1]
                if len(cs) < st.get('slow', 21) + 2: continue
                fn = np.mean if st.get('ma') == 'sma' else None
                f1 = ema(cs, st.get('fast', 9)); s1_ = ema(cs, st.get('slow', 21))
                if f1[-1] > s1_[-1] and f1[-2] <= s1_[-2]: dr = 1
                elif f1[-1] < s1_[-1] and f1[-2] >= s1_[-2]: dr = -1
            elif T == 'vwap_cross':
                v, vp = vwap_at(mc - 1), vwap_at(m - 1)
                if c > v and pc <= vp: dr = 1
                elif c < v and pc >= vp: dr = -1
            elif T == 'at_time':
                # (v4) a decision at a set time: the side of the price vs 50% of the range so far and / or the VWAPs
                if mc != hm(st['time']): continue
                rs0 = hm(st.get('range_start', spec.get('session', ['09:30'])[0]))
                sel = one[(one[:, 0] >= rs0) & (one[:, 0] < mc)]
                if len(sel) < 5: continue
                H, L = sel[:, 1].max(), sel[:, 2].min(); R = H - L; md = (H + L) / 2
                refs = {'mid': md, 'vwap': vwap_at(mc - 1), 'ovwap': ovwap_at(mc - 1), 'open': open_px}
                by = [refs[k] for k in st.get('by', ['mid', 'vwap']) if k in refs]
                dr = 1 if all(c > r for r in by) else -1 if all(c < r for r in by) else 0
            elif T == 'open_drive':
                at = s0 + int(st.get('minutes', 15))
                if mc != at: continue
                dr = 1 if c > open_px else -1 if c < open_px else 0
            elif T == 'gap':
                if mc != s0 + tf or not pclose: continue
                gp = (open_px - pclose) / pclose * 100
                if abs(gp) < st.get('min_pct', 0.2): continue
                dr = -1 if gp > 0 else 1   # fill
            if st.get('direction', 'with') == 'fade': dr = -dr
            if st.get('side') == 'long' and dr < 0: dr = 0
            if st.get('side') == 'short' and dr > 0: dr = 0
            if dr == 0: continue
            # bar filters
            bad = False
            for f in filt:
                if f['type'] == 'vwap_side' and (c - vwap_at(mc - 1)) * dr < 0: bad = True
                if f['type'] == 'ovwap_side' and (c - ovwap_at(mc - 1)) * dr < 0: bad = True
                if f['type'] == 'mid_side' and H is not None and R and (c - (H + L) / 2) * dr < 0: bad = True
                if f['type'] == 'trend_ema' and emas is not None and (c - emas[i]) * dr < 0: bad = True
            if bad: continue
            e = c
            # stop
            sT = stp['type']
            if sT == 'range_opposite' and H is not None and R: sp = L if dr == 1 else H
            elif sT == 'range_mid' and H is not None and R: sp = (H + L) / 2 - dr * stp.get('buf', 0) * R   # buf: a share of the range beyond 50%
            elif sT == 'atr': sp = e - dr * stp.get('k', 1.5) * (atr[i] if not math.isnan(atr[i]) else b.h[i] - b.l[i])
            elif sT == 'points': sp = e - dr * stp['v']
            elif sT == 'pct': sp = e * (1 - dr * stp['v'] / 100)
            else:
                k = int(stp.get('bars', 3)); sp = (b.l[max(0, i - k + 1):i + 1].min() if dr == 1 else b.h[max(0, i - k + 1):i + 1].max())
            risk = (e - sp) * dr
            if risk <= 0: continue
            rest = one[(one[:, 0] >= mc) & (one[:, 0] < xt + 1)]
            if not len(rest): continue
            res = {'day': str(day), 'm': mc, 'd': dr, 'risk': float(risk)}
            def sim(tp):
                s = sp; hit_be = False
                for mm, hh, ll, cc in rest:
                    if (ll <= s) if dr == 1 else (hh >= s): return (s - e) * dr
                    if tp is not None and ((hh >= tp) if dr == 1 else (ll <= tp)): return (tp - e) * dr
                    if be and not hit_be and ((hh - e) if dr == 1 else (e - ll)) >= be * risk: s = e; hit_be = True
                return (rest[-1, 3] - e) * dr
            def tgt(t):
                tt = t['type']
                if tt == 'ext' and R: return (H + t['v'] * R) if dr == 1 else (L - t['v'] * R)
                if tt == 'r': return e + dr * t['v'] * risk
                if tt == 'points': return e + dr * t['v']
                if tt == 'pct': return e * (1 + dr * t['v'] / 100)
                if tt == 'atr': return e + dr * t.get('k', 2) * atr[i]
                return None
            t0 = tgt(tg)
            if t0 is not None and (t0 - e) * dr <= cost: continue      # the entry is already at / past the target: no trade
            variants = {'spec': t0, '1R': tgt({'type': 'r', 'v': 1}), '2R': tgt({'type': 'r', 'v': 2}),
                        '3R': tgt({'type': 'r', 'v': 3}), 'EOD': None}
            for k, tp in variants.items(): res[k] = (sim(tp) - cost) / risk
            trades.append(res); n += 1; won = res['spec'] > 0
            if n >= maxd or (won and saw): break
    return trades

def stats(tr, key, sel=None):
    tr = [t for t in tr if sel is None or sel(t['day'])]
    if not tr: return None
    x = np.array([t[key] for t in tr]); y = pd.Series([t['day'][:4] for t in tr])
    eq = np.cumsum(x); dd = float((np.maximum.accumulate(eq) - eq).max())
    by = pd.Series(x).groupby(y).mean().round(3).to_dict()
    gp, gl = x[x > 0].sum(), -x[x < 0].sum()
    return {'n': len(x), 'win': round(float((x > 0).mean() * 100), 1), 'avgR': round(float(x.mean()), 3),
            'sumR': round(float(x.sum()), 1), 'pf': round(float(gp / gl), 2) if gl else None, 'maxddR': round(dd, 1),
            'years_pos': f"{sum(v > 0 for v in by.values())}/{len(by)}", 'by_year': by}

IS = lambda d: d < '2024'      # the variant is picked on 2020-2023 ...
OOS = lambda d: d >= '2024'    # ... and judged on 2024-2026 it never saw
EXITS = ('spec', '1R', '2R', '3R', 'EOD')

def variants(sp):
    """the spec as read + one change at a time: confirmation, stop, VWAP / trend filter, and the opposite direction
    (a wrong reading of the direction would show up as a strong 'fade')"""
    import copy
    out = [('як у відео', sp)]
    def v(label, f):
        x = copy.deepcopy(sp); f(x); out.append((label, x))
    st = sp.get('setup', {})
    if st.get('type') in ('range_break', 'level_break'):
        alt = 'wick' if st.get('confirm', 'close') == 'close' else 'close'
        v(f'вхід по {"тіні" if alt == "wick" else "закриттю"}', lambda x: x['setup'].__setitem__('confirm', alt))
    rng = st.get('type') in ('range_break', 'level_break', 'at_time')
    for nm, stop in [('стоп свінг', {'type': 'swing', 'bars': 3}), ('стоп ATR', {'type': 'atr', 'k': 1.5})] + \
                    ([('стоп середина', {'type': 'range_mid'}), ('стоп протилежний край', {'type': 'range_opposite'})] if rng else []):
        if sp.get('stop', {}).get('type') != stop['type']: v(nm, lambda x, stop=stop: x.__setitem__('stop', stop))
    has = lambda t: any(f.get('type') == t for f in sp.get('filters', []))
    if has('vwap_side'): v('без VWAP', lambda x: x.__setitem__('filters', [f for f in x.get('filters', []) if f['type'] != 'vwap_side']))
    else: v('+ VWAP', lambda x: x.setdefault('filters', []).append({'type': 'vwap_side'}))
    if not has('trend_ema'): v('+ тренд EMA200', lambda x: x.setdefault('filters', []).append({'type': 'trend_ema', 'len': 200}))
    if st.get('type') != 'gap':
        v('НАВПАКИ', lambda x: x['setup'].__setitem__('direction', 'fade' if st.get('direction', 'with') == 'with' else 'with'))
    return out

def sweep(sp, sym):
    rows = []
    for label, x in variants(sp):
        try: tr = run(x, sym)
        except Exception as ex: continue
        for e in EXITS:
            a = stats(tr, e)
            if not a: continue
            rows.append({'var': label, 'exit': e, 'all': a, 'is': stats(tr, e, IS), 'oos': stats(tr, e, OOS)})
    return rows

def verdict(s):
    if not s or s['n'] < 100: return 'замало угод'
    if s['avgR'] >= 0.1 and s['pf'] and s['pf'] >= 1.2 and int(s['years_pos'].split('/')[0]) >= 0.7 * int(s['years_pos'].split('/')[1]): return 'ЦІКАВО'
    if s['avgR'] > 0.03: return 'слабкий плюс'
    return 'нуль/мінус'

def judge(rows):
    """best variant on 2020-2023 (>= 60 trades there), then its 2024-2026 result decides"""
    ok = [r for r in rows if r['is'] and r['is']['n'] >= 60 and r['oos'] and r['oos']['n'] >= 30]
    if not ok: return None, 'замало угод'
    b = max(ok, key=lambda r: r['is']['avgR'])
    i_, o_ = b['is']['avgR'], b['oos']['avgR']
    med = float(np.median([r['oos']['avgR'] for r in ok])); share = sum(r['all']['avgR'] > 0 for r in ok) / len(ok)
    if i_ >= 0.05 and o_ >= 0.08 and (b['oos']['pf'] or 0) >= 1.15: v = '⭐ ЦІКАВО'
    elif (i_ > 0.03 and o_ > 0.03) or (share >= 0.7 and med > 0.02): v = '🔎 варто глянути'   # a steady small plus over most variants counts too
    else: v = 'нуль/мінус'
    b = dict(b, med=round(med, 3), share=round(share, 2))
    return b, v

KNOWN = {'setup': {'range_break', 'level_break', 'ma_cross', 'vwap_cross', 'open_drive', 'gap', 'at_time'},
         'stop': {'swing', 'range_opposite', 'range_mid', 'atr', 'points', 'pct'},
         'target': {'ext', 'r', 'points', 'pct', 'atr', 'eod'},
         'filter': {'range_pct', 'vwap_side', 'ovwap_side', 'mid_side', 'trend_ema', 'weekday', 'gap_pct'}}

def validate(sp):  # spec problems the tester would silently ignore
    bad = []
    if sp.get('setup', {}).get('type') not in KNOWN['setup']: bad.append(f"setup {sp.get('setup', {}).get('type')}")
    if sp.get('stop', {}).get('type', 'swing') not in KNOWN['stop']: bad.append(f"stop {sp['stop'].get('type')}")
    if sp.get('target', {}).get('type', 'eod') not in KNOWN['target']: bad.append(f"target {sp['target'].get('type')}")
    bad += [f"filter {f.get('type')}" for f in sp.get('filters', []) if f.get('type') not in KNOWN['filter']]
    bad += [f"instrument {x}" for x in sp.get('instruments', []) if x not in COST]
    try:
        for k in ('session', 'entry_window'):
            if k in sp: [hm(x) for x in sp[k]]
        if sp.get('setup', {}).get('type') == 'range_break': [hm(x) for x in sp['setup']['range']]
    except Exception: bad.append('bad time format')
    return bad

def test_file(path):
    doc = json.load(open(path))
    out = {'source': doc.get('source'), 'title': doc.get('title'), 'strategies': []}
    lines = []
    for sp in doc.get('strategies', []):
        if not sp.get('testable', True):
            out['strategies'].append({'name': sp.get('name'), 'skipped': sp.get('why_not', 'not testable')})
            lines.append(f"- **{sp.get('name')}**: не тестується ({sp.get('why_not', '')})"); continue
        bad = validate(sp)
        if bad:
            out['strategies'].append({'name': sp.get('name'), 'invalid': bad})
            lines.append(f"- **{sp.get('name')}**: ⚠️ правила не вклались у формат ({', '.join(bad)}), треба глянути вручну"); continue
        if sp.get('rules_uk'): lines.append(f"  _правила:_ {sp['rules_uk']}")
        ev = sp.get('evidence') or {}
        filled = [k for k, v in ev.items() if isinstance(v, str) and 'not said' in v.lower()]
        if filled: lines.append(f"  _додумано Gemini (у відео не сказано):_ {', '.join(filled)}")
        for sym in sp.get('instruments', ['US100']):
            if sym not in COST: continue
            try: rows = sweep(sp, sym)
            except Exception as ex:
                lines.append(f"- **{sp.get('name')}** {sym}: помилка {ex}"); continue
            base = next((r for r in rows if r['var'] == 'як у відео' and r['exit'] == 'spec'), None)
            best, vd = judge(rows)
            npos = sum(1 for r in rows if r['all']['avgR'] > 0 and r['all']['n'] >= 100)
            out['strategies'].append({'name': sp.get('name'), 'sym': sym, 'reading': sp.get('reading'), 'rows': rows,
                                      'best': best and {'var': best['var'], 'exit': best['exit']}, 'verdict': vd})
            if not base: lines.append(f"- **{sp.get('name')}** {sym}: 0 угод"); continue
            s_ = base['all']
            ln = (f"- **{sp.get('name')}** {sym}: як у відео {s_['n']} угод, win {s_['win']}%, {s_['avgR']:+.3f}R, PF {s_['pf']}, "
                  f"роки в плюсі {s_['years_pos']} | варіантів у плюсі {npos}/{len(rows)}")
            if best:
                ln += (f" | найкращий на 2020–23: {best['var']}, вихід {best['exit']} {best['is']['avgR']:+.3f}R → "
                       f"на 2024–26 {best['oos']['avgR']:+.3f}R (PF {best['oos']['pf']}); медіана всіх варіантів на 2024–26 {best['med']:+.3f}R → **{vd}**")
            fade = [r for r in rows if r['var'] == 'НАВПАКИ' and r['exit'] == 'spec']
            if fade and fade[0]['all']['avgR'] > 0.05 and fade[0]['all']['avgR'] > s_['avgR'] + 0.1:
                ln += ' ⚠️ навпаки працює краще — перевірити, чи правильно зрозумілий напрям'
            lines.append(ln)
    os.makedirs('results', exist_ok=True)
    json.dump(out, open(os.path.join('results', os.path.basename(path)), 'w'), ensure_ascii=False, indent=1, default=str)
    head = f"**{doc.get('title', os.path.basename(path))}**" + (f" — {doc['source']}" if doc.get('source') else '')
    summ = doc.get('summary_uk')
    ag = doc.get('agree')
    if ag:
        lines.insert(0, f"два незалежні прочитання збіглися в {ag['same']}/{ag['of']} пунктах" + (f" (різниця: {', '.join(ag['diff'])})" if ag['diff'] else ' ✅'))
    ck = doc.get('check')
    if ck:
        lines.insert(0, f"перевірка відповідності відео: {ck.get('score', '?')}/10" + (' ✅' if ck.get('ok') and (ck.get('score') or 0) >= 7 else ' ⚠️ ' + '; '.join(ck.get('issues', [])[:4])))
    return '\n'.join([head] + ([summ] if summ else []) + lines)

if __name__ == '__main__':
    print('\n\n'.join(test_file(p) for p in sys.argv[1:]))
