#!/usr/bin/env bash
# minute bars from Dukascopy (free) -> data/<SYM>.parquet, only for the instruments of ideas not tested yet
# (args: the symbols; none -> nothing to do). The workflow caches data/ for a week.
set -euo pipefail
mkdir -p data raw
TO=$(date -u +%F)
declare -A I=([US100]=usatechidxusd [US30]=usa30idxusd [US500]=usa500idxusd [XAUUSD]=xauusd)
[ $# -eq 0 ] && { echo "no new ideas - no data needed"; exit 0; }
for S in "$@"; do
  [ -n "${I[$S]:-}" ] || continue
  [ -f "data/$S.parquet" ] && continue
  echo "fetch $S"
  npx -y dukascopy-node@latest -i "${I[$S]}" -from 2020-01-01 -to "$TO" -t m1 -v true -f csv -dir raw -fn "$S" -s -r 3 -bs 30 -bp 200
  python -c "
import pandas as pd; d=pd.read_csv('raw/$S.csv')
cols=[c for c in ['timestamp','open','high','low','close','volume'] if c in d.columns]
d=d[cols].astype({c:'float32' for c in cols if c!='timestamp'})
d.to_parquet('data/$S.parquet',compression='zstd'); print('$S', len(d))"
done
