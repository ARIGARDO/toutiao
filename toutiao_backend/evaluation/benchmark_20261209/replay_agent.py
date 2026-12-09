"""Redact and summarize locally retained S07 merged traces; no model calls."""
import json, math, statistics, sys
from pathlib import Path

source = Path(sys.argv[1])
out = Path(sys.argv[2])
methods = ('advanced_rag', 'react_no_router', 'router_react')
traces = {}
for method in methods:
    rows = [json.loads(line) for line in (source / f'{method}-merged.jsonl').read_text().splitlines()]
    traces[method] = {row['id']:row for row in rows}
    if len(traces[method]) != len(rows): raise ValueError('duplicate task IDs')
common = set.intersection(*(set(traces[m]) for m in methods))
common = sorted(i for i in common if all(traces[m][i].get('status') not in ('service_error','exception','timeout') for m in methods))
with out.open('x', encoding='utf-8') as f:
    for m in methods:
        for i in common:
            r = traces[m][i]
            budget = r.get('budget') if isinstance(r.get('budget'),dict) else {}
            row = {'id':i,'method':m,'status':r.get('status'),'success':r.get('success'), 'elapsed_seconds':r.get('elapsed'),'tool_calls':budget.get('tool_calls'),'input_tokens':budget.get('input_tokens'),'output_tokens':budget.get('output_tokens')}
            f.write(json.dumps(row,ensure_ascii=False)+'\n')
for m in methods:
    rows = [traces[m][i] for i in common]
    times = sorted(r['elapsed'] for r in rows if isinstance(r.get('elapsed'),(int,float)))
    print(json.dumps({'method':m,'paired_n':len(rows),'success':sum(r.get('success') is True for r in rows), 'latency_n':len(times),'mean_s':statistics.mean(times) if times else None,'median_s':statistics.median(times) if times else None,'p95_s':times[math.ceil(.95*len(times))-1] if times else None,'budget_present':sum(isinstance(r.get('budget'),dict) for r in rows)},ensure_ascii=False))
