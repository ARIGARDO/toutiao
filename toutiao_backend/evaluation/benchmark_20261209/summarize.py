"""Summarize saved preprocessing samples and optional locally retained historical traces."""
import json, math, statistics, sys
from pathlib import Path

here = Path(__file__).resolve().parent
root = here.parents[2]

def stats(values):
    if not values: return None
    values = sorted(values)
    return {'n':len(values), 'mean':statistics.mean(values), 'median':statistics.median(values), 'p95_nearest_rank':values[math.ceil(.95*len(values))-1]}

rows = [json.loads(s) for s in (here/'preprocess.jsonl').read_text().splitlines()]
summary = {}
for size in sorted({r['size'] for r in rows}):
    subset = [r for r in rows if r['size']==size and not r['warmup']]
    ok = [r for r in subset if r['status']=='ok']
    summary[str(size)] = {'latency_ms':stats([r['elapsed_ms'] for r in ok]), 'python_peak_bytes':stats([r['python_peak_bytes'] for r in ok]), 'failures':len(subset)-len(ok), 'chunks':sorted({r['chunks'] for r in ok}), 'mean_docs_per_second':size*1000/statistics.mean([r['elapsed_ms'] for r in ok]) if ok else None}
print(json.dumps({'preprocess': summary}, ensure_ascii=False, indent=2))
