# Strategy spec (JSON) understood by tester.py

One idea file = `{"source", "title", "summary_uk", "strategies": [spec, ...]}`.

```jsonc
{
  "name": "short name",
  "testable": true,                  // false if the rules are discretionary / need data we lack (order flow, options, news)
  "why_not": "",                     // reason when testable=false
  "instruments": ["US100"],          // any of US100, US30, US500, XAUUSD (NQ/MNQ -> US100, ES -> US500, YM -> US30, GC -> XAUUSD)
  "tz": "America/New_York",          // timezone of all times below
  "session": ["09:30", "16:00"],     // the trading day; positions are closed at exit_time or session end
  "tf": 5,                           // signal bar minutes: 1, 2, 3, 5, 15, 30, 60
  "setup": {
    // one of:
    "type": "range_break", "range": ["09:30", "10:30"], "confirm": "close" | "wick", "direction": "with" | "fade"
    // "type": "level_break", "level": "pdh_pdl" | "onh_onl" | "prev_close", "confirm": ..., "direction": ...
    // "type": "ma_cross", "fast": 9, "slow": 21, "direction": ...
    // "type": "vwap_cross", "direction": ...
    // "type": "open_drive", "minutes": 15, "direction": ...   (direction of the first N minutes of the session)
    // "type": "gap", "min_pct": 0.2                           (fade the opening gap vs the previous session close)
    // "type": "at_time", "time": "10:25", "range_start": "09:30", "by": ["mid", "vwap", "ovwap", "open"]
    //      (a decision at a set time: long if the price is above ALL the listed references, short if below all;
    //       mid = 50% of the range since range_start, vwap = session VWAP, ovwap = overnight VWAP from 18:00, open = session open)
    // optional "side": "long" | "short"
  },
  "entry_window": ["10:30", "15:00"],
  "filters": [                        // optional, all must pass
    {"type": "range_pct", "min": 0, "max": 1},      // size of the setup range in % of price
    {"type": "vwap_side"},                          // long only above session VWAP, short only below
    {"type": "ovwap_side"},                         // the same for the overnight VWAP (from 18:00 the day before)
    {"type": "mid_side"},                           // long only above 50% of the setup range, short only below
    {"type": "trend_ema", "len": 200},              // with the EMA(len) on the signal tf
    {"type": "weekday", "days": [1, 2, 3, 4, 5]},
    {"type": "gap_pct", "min": -99, "max": 99}
  ],
  "stop": {"type": "swing", "bars": 3} ,           // | range_opposite | range_mid{buf: share of the range beyond 50%} | atr{k} | points{v} | pct{v}
  "target": {"type": "ext", "v": 0.1},             // | r{v} | points{v} | pct{v} | atr{k} | eod
  "breakeven_at_r": null,                          // move stop to entry after +N R
  "exit_time": "15:55",
  "max_trades_day": 2,
  "stop_after_win": true
}
```

The tester always also reports the same entries with 1R / 2R / 3R targets and hold-to-close (EOD), so a bad exit
doesn't hide a good entry. VWAPs are volume weighted (Dukascopy volume). Costs per trade: US100 1.5, US30 2.5, US500 0.5, XAUUSD 0.35 (price units).

## How an idea is judged (tester v3)
- Gemini reads the transcript twice, independently; both readings are tested, and how many key fields they share is shown.
- Each reading is run as stated and with one change at a time: wick / close confirmation, four stop types, VWAP and
  EMA200 filters on / off, and the opposite direction (a strong "fade" flags a misread direction). Every run is scored with
  five exits (as stated, 1R, 2R, 3R, hold to the close).
- The best combination is picked on 2020-2023 only and judged on 2024-2026, which it never saw.
- ⭐ ЦІКАВО: picked >= +0.05R and unseen >= +0.08R with PF >= 1.15. 🔎 варто глянути: both > +0.03R, or >= 70% of the
  combinations positive with the unseen-period median > +0.02R. Those go to a manual check, never straight to a bot.

## Triage (ingest v11)
Before any transcript, Flash-Lite reads only the title and description and sorts the video: mechanical -> processed;
orderflow (delta / footprint), dom (order book, Bookmap, heatmap), no_rules -> state/later.json with the reason,
no quota spent. To bring a category back (e.g. when footprint data exists), delete its entries from state/later.json.
