#!/usr/bin/env bash
# minute bars from Dukascopy (free) -> data/<SYM>.parquet; the workflow caches data/ so this runs once a week
set -euo pipefail
mkdir -p data raw
TO=$(date -u +%F)
declare -A I=([US100]=usatechidxusd [US30]=usa30idxusd [US500]=usa500idxusd [XAUUSD]=xauusd)
for S in "${!I[@]}"; do
  [ -f "data/$S.parquet" ] && continue
  echo "fetch $S"
  npx -y dukascopy-node@latest -i "${I[$S]}" -from 2020-01-01 -to "$TO" -t m1 -f csv -dir raw -fn "$S" -s -r 3 -bs 30 -bp 200
  python -c "
import pandas as pd; d=pd.read_csv('raw/$S.csv')
d=d[['timestamp','open','high','low','close']].astype({c:'float32' for c in ['open','high','low','close']})
d.to_parquet('data/$S.parquet',compression='zstd'); print('$S', len(d))"
done
