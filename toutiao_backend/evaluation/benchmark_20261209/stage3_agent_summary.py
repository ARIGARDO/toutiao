"""Summarize recorded live Agent JSONL; incomplete and failed tasks remain in denominators."""
import json,math,statistics,sys
from collections import Counter
from pathlib import Path
rows=[json.loads(x) for x in Path(sys.argv[1]).read_text().splitlines()]
tasks=[x for x in rows if x.get('kind')=='task']; modes=('advanced_rag','react_no_router','router_react')

def stats(values):
 v=sorted(values)
 return {'n':len(v),'mean':statistics.mean(v),'p50':statistics.median(v),'p95':v[math.ceil(.95*len(v))-1]} if v else None

def report(data,planned):
 statuses=Counter(str(x.get('status')) for x in data)
 inputs=[x['input_tokens'] for x in data if isinstance(x.get('input_tokens'),int)]
 outputs=[x['output_tokens'] for x in data if isinstance(x.get('output_tokens'),int)]
 budgets=[x['budget'] for x in data if isinstance(x.get('budget'),dict)]
 return {'planned':planned,'recorded':len(data),'unrecorded':planned-len(data),'success':sum(x.get('success') is True for x in data),'success_rate_all_planned':sum(x.get('success') is True for x in data)/planned if planned else None,'statuses':dict(statuses),'latency_seconds':stats([x['elapsed_seconds'] for x in data if isinstance(x.get('elapsed_seconds'),(int,float))]),'llm_calls':sum(x.get('calls',0) for x in data),'usage_complete_tasks':len(inputs),'input_tokens_known':sum(inputs),'output_tokens_known':sum(outputs),'budget_present_tasks':len(budgets),'tool_calls_known':sum(x.get('tool_calls',0) for x in budgets),'decisions_known':sum(x.get('decisions',0) for x in budgets),'errors':dict(Counter(str(x.get('error')) for x in data if x.get('error')))}
result={}
expected_categories={'single_tool':10,'multi_tool':10,'cross_news':10,'stats':5,'edge':5}
for m in modes:
 a=[x for x in tasks if x['method']==m]
 result[m]={'all':report(a,40),'categories':{cat:report([x for x in a if x.get('category')==cat],n) for cat,n in expected_categories.items()}}
by={(x['id'],x['method']):x for x in tasks}
valid=lambda x:x.get('status') not in ('service_error','exception','timeout','skipped',None)
common=[i for i in sorted({x['id'] for x in tasks}) if all((i,m) in by and valid(by[(i,m)]) for m in modes)]
result['common_valid']={'n':len(common),'ids':common,'successes':{m:sum(by[(i,m)].get('success') is True for i in common) for m in modes},'note':'selection on service completion, not main task denominator'}
print(json.dumps(result,ensure_ascii=False,indent=2))
