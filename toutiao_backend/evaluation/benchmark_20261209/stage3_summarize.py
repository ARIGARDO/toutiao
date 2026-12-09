"""Summarize fixed 40-query experiment, with separate frozen splits and failures."""
import json,math,statistics,sys
from collections import Counter,defaultdict
from pathlib import Path
rows=[json.loads(s) for s in Path(sys.argv[1]).read_text().splitlines()]
rows=[r for r in rows if r.get('kind')=='measurement' and not r['warmup']]

def stats(a):
 a=sorted(a)
 return {'n':len(a),'mean':statistics.mean(a),'p50':statistics.median(a),'p95':a[math.ceil(.95*len(a))-1]} if a else None

def group(data):
 q=[r for r in data if r.get('metrics') and r['metrics']['status']=='ok']
 return {'total':len(data),'success_status_counts':dict(Counter(str(r.get('status')) for r in data)),'scored_positive_cases':len(q),'no_positive_label':sum((r.get('metrics') or {}).get('status')=='no_positive_labels' for r in data),'failed':sum(r.get('status') not in ('ok','no_evidence') for r in data),'degraded':sum(bool(r.get('warnings')) or r.get('strategy')!=r['mode'] for r in data),'latency_ms':stats([r['elapsed_seconds']*1000 for r in data]),'quality':{k:statistics.mean(r['metrics'][k] for r in q) if q else None for k in ('recall','mrr','ndcg','hit_rate')}}
output={}
for mode in ('dense','bm25','hybrid','hybrid_rerank'):
 data=[r for r in rows if r['mode']==mode]
 output[mode]={'all':group(data),'test':group([r for r in data if r['split']=='test']),'development':group([r for r in data if r['split']=='development']), 'by_category':{c:group([r for r in data if r['category']==c]) for c in sorted({r['category'] for r in data})}}
by={(r['id'],r['mode']):r for r in rows}; differences=[]
for i in sorted({r['id'] for r in rows}):
 a=by.get((i,'hybrid'));b=by.get((i,'hybrid_rerank'))
 if a and b and a.get('metrics') and b.get('metrics') and a['metrics']['status']==b['metrics']['status']=='ok':
  differences.append({'id':i,'split':a['split'],'category':a['category'],'mrr_delta':b['metrics']['mrr']-a['metrics']['mrr'],'ndcg_delta':b['metrics']['ndcg']-a['metrics']['ndcg'],'recall_delta':b['metrics']['recall']-a['metrics']['recall'],'hybrid_news_ids':a['news_ids'],'rerank_news_ids':b['news_ids']})
output['reranker_comparison']={'positive_cases':len(differences),'mrr_improved':sum(r['mrr_delta']>1e-12 for r in differences),'mrr_worsened':sum(r['mrr_delta']<-1e-12 for r in differences),'mrr_unchanged':sum(abs(r['mrr_delta'])<=1e-12 for r in differences),'ndcg_improved':sum(r['ndcg_delta']>1e-12 for r in differences),'ndcg_worsened':sum(r['ndcg_delta']<-1e-12 for r in differences),'cases':differences}
print(json.dumps(output,ensure_ascii=False,indent=2))
