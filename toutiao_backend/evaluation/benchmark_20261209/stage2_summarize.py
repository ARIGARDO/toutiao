"""Summarize stage2 real retrieval; quality counts each case once, no cherry-picking."""
import json, math, statistics, sys
from collections import Counter
from pathlib import Path

def stats(values):
    a=sorted(x for x in values if isinstance(x,(float,int)))
    if not a: return None
    return {'n':len(a),'mean':statistics.mean(a),'p50':statistics.median(a),'p95':a[math.ceil(.95*len(a))-1]}

rows=[json.loads(s) for s in Path(sys.argv[1]).read_text().splitlines()]
rows=[r for r in rows if r.get('kind')=='measurement' and not r['warmup']]
result={}
for mode in ('dense','bm25','hybrid','hybrid_rerank'):
    data=[r for r in rows if r['mode']==mode]
    first={}
    for r in data: first.setdefault(r['id'],r)
    q=[r for r in first.values() if r.get('metrics') and r['metrics']['status']=='ok']
    stages=['dense_seconds','bm25_seconds','fusion_seconds','rerank_seconds','validation_before_seconds','validation_final_seconds']
    timings={s:stats([r.get('timings',{}).get(s) for r in data]) for s in stages}
    timings.update(encoding=stats([r.get('query_encode_seconds') for r in data]),coverage=stats([r.get('coverage_seconds') for r in data]),context=stats([r.get('context_seconds') for r in data]))
    result[mode]={'samples':len(data),'unique_questions':len(first),'status_counts':dict(Counter(str(r.get('status')) for r in data)),'degradations':sum(bool(r.get('warnings')) or r.get('strategy')!=mode for r in data),'context_failures':sum(r.get('context_status')!='ok' for r in data),'latency_seconds':stats([r['elapsed_seconds'] for r in data]),'quality_n':len(q),'quality':{k:statistics.mean(r['metrics'][k] for r in q) if q else None for k in ('recall','mrr','ndcg','hit_rate')},'stages_seconds':timings,'unstable_rankings':sum(len({tuple(r.get('news_ids',[])) for r in data if r['id']==i})>1 for i in first)}
print(json.dumps(result,ensure_ascii=False,indent=2))
