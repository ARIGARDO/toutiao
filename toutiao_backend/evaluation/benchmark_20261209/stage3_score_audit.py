"""Offline differential audit; never calls a model or executes historical main()."""
import ast,collections,hashlib,json,sys
from pathlib import Path

here=Path(__file__).resolve().parent
backend=here.parents[1]; root=backend.parent
old=here/'stage3_agent_evaluator_baseline.txt'; new=backend/'scripts/run_agent_eval.py'; runner=here/'stage2_agent.py'
casefile=root/'docs/s07/agent-tasks-frozen.jsonl'
EXPECTED='a1cf0ec50b2e449d92bb95adbee88a7d63a6819911a02baa5d6eedf66b89c8d2'
def digest(path): return hashlib.sha256(path.read_bytes()).hexdigest()
if digest(old)!=EXPECTED: raise RuntimeError('historical evaluator digest differs')
def tree(p): return ast.parse(p.read_text())
oldtree=tree(old); newtree=tree(new)
# Only the previous unconditional top-level asyncio.run is wrapped in __main__ guard.
assert ast.dump(ast.Module(body=oldtree.body[:-1],type_ignores=[]),include_attributes=False)==ast.dump(ast.Module(body=newtree.body[:-1],type_ignores=[]),include_attributes=False)
assert isinstance(newtree.body[-1],ast.If) and ast.dump(oldtree.body[-1],include_attributes=False)==ast.dump(newtree.body[-1].body[0],include_attributes=False)
sys.path.insert(0,str(backend))
from scripts.run_agent_eval import fact_hit

def success_block(t):
    matches=[n for n in ast.walk(t) if isinstance(n,ast.If) and isinstance(n.test,ast.UnaryOp) and isinstance(n.test.op,ast.Not) and isinstance(n.test.operand,ast.Subscript) and isinstance(n.test.operand.value,ast.Name) and n.test.operand.value.id=='case' and isinstance(n.test.operand.slice,ast.Constant) and n.test.operand.slice.value=='answerable']
    if len(matches)!=1: raise ValueError('ambiguous success block')
    return compile(ast.fix_missing_locations(ast.Module(body=[matches[0]],type_ignores=[])),'<audit>','exec')
oldcode=success_block(oldtree); draftcode=success_block(tree(runner))
cases={r['id']:r for r in map(json.loads,casefile.read_text().splitlines())}
expected={'s07-31':'403','s07-32':'category_id','s07-33':'3421499','s07-34':'month','s07-35':'42'}
def compare(case,answer,status):
    env={'case':case,'answer':answer or '', 'status':status,'stats_expected':expected,'expected':expected,'fact_hit':fact_hit}
    a=env.copy(); b=env.copy(); exec(oldcode,a); exec(draftcode,b)
    return bool(a['success']),bool(b['success'])
checks=[]
for c in cases.values():
 for answer,status in [(c.get('reference_answer') or '', 'complete'),('', 'service_error'),('', 'partial'),('未披露','insufficient'),('错误答案 123','complete'),('相关的数字 2024 3.4 2.8 15 200 247','partial'),(None,'exception')]:
    a,b=compare(c,answer,status); checks.append((a,b))
history=collections.Counter(); disagreements=[]
for p in sorted((root/'docs/s07/evidence').glob('*-merged.jsonl')):
 for row in map(json.loads,p.read_text().splitlines()):
    c=cases[row['id']]; a,b=compare(c,row.get('answer'),row.get('status')); checks.append((a,b))
    history['rows']+=1
    if c['category']=='stats': history['stats_unverifiable_without_original_snapshot']+=1; continue
    if row.get('success') is None: history['success_missing']+=1; continue
    history['recorded_agree' if a==row['success'] else 'recorded_disagree']+=1
    if a!=row['success']: disagreements.append({'method':p.stem,'id':row['id'],'status':row.get('status'),'recomputed':a,'recorded':row['success']})
def assignments(t, names):
    found=[]
    for n in ast.walk(t):
        if isinstance(n,ast.Assign) and len(n.targets)==1 and isinstance(n.targets[0],ast.Name) and n.targets[0].id in names:
            found.append(n)
    # ast traversal preserves order for these consecutive statements; duplicates fail closed.
    if {n.targets[0].id for n in found} != set(names) or len(found)!=len(names): raise ValueError('ambiguous auxiliary score block')
    order={name:i for i,name in enumerate(names)}
    found.sort(key=lambda n:order[n.targets[0].id])
    return compile(ast.fix_missing_locations(ast.Module(body=found,type_ignores=[])),'<aux>','exec')
old_aux=assignments(oldtree,['used','expected','tool_ok','invalid'])
draft_aux=assignments(tree(runner),['used','expected_tools','tool_ok','invalid','termination_ok'])
aux_checks=0; aux_mismatches=0
for p in sorted((root/'docs/s07/evidence').glob('*-merged.jsonl')):
 for row in map(json.loads,p.read_text().splitlines()):
    case=cases[row['id']]; result={'tool_trace':row.get('tool_trace')}; status=row.get('status')
    force={'advanced_rag':'rag','react_no_router':'agent','router_react':None}[row['method']]
    env={'result':result,'case':case,'status':status,'force':force,'trace':result['tool_trace'] or []}
    a=env.copy();b=env.copy();exec(old_aux,a);exec(draft_aux,b)
    old_termination=(status in {'complete','partial'}) if case['answerable'] else status=='insufficient'
    aux_checks+=1
    if (a['used'],a['tool_ok'],a['invalid'],old_termination)!=(b['used'],b['tool_ok'],b['invalid'],b['termination_ok']):aux_mismatches+=1
result={'auxiliary_comparisons':aux_checks,'auxiliary_mismatches':aux_mismatches,'baseline_sha256':digest(old),'current_sha256':digest(new),'dataset_sha256':digest(casefile),'draft_sha256':digest(runner),'unchanged_full_original_logic_except_main_guard':True,'direct_reuse':'scripts.run_agent_eval.fact_hit','cases':len(cases),'differential_comparisons':len(checks),'differential_mismatches':sum(a!=b for a,b in checks),'historical_replay':dict(history),'history_disagreements':disagreements,'limitations':['historical answer fields truncated to 600 characters','stats original snapshot values not independently reconstructed','other evaluation fields are not part of the success-block differential','stored historical labels are not independent human judgments']}
print(json.dumps(result,ensure_ascii=False,indent=2))
if result['differential_mismatches'] or result['auxiliary_mismatches']: sys.exit(1)
