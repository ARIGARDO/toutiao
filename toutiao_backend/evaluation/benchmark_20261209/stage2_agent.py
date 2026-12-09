"""Authorized single-budget Agent experiment on isolated historical evaluation DB."""
import asyncio, hashlib, json, os, sys, time
from pathlib import Path
from uuid import uuid4
sys.path.insert(0,str(Path(__file__).resolve().parents[2]))
from sqlalchemy import func,select
from sqlalchemy.ext.asyncio import async_sessionmaker,create_async_engine
from config.db_conf import async_engine
from config.index_conf import IndexSettings
from config.llm_conf import load_model_settings
from crud import users as user_crud
from models.news import News
from models.users import User
from services.agent.service import AgentService
from services.conversations.store import ConversationStore
from services.indexing.source import NewsSource
from services.rag.generation import answer_model_settings
from services.rag.search import open_search
from evaluation.budget_guard import CallBudget,guarded_manager
from scripts.run_agent_eval import fact_hit

ROOT=Path(__file__).resolve().parents[3]
HERE=Path(__file__).resolve().parent
DATA=ROOT/'docs/s07/agent-tasks-frozen.jsonl'
SHA='f3db381666e34c79116a144f7d75a9b93f4577ed372efe6f50dbd592275f709d'
MODES=(('advanced_rag','rag'),('react_no_router','agent'),('router_react',None))

async def main():
    raw=DATA.read_bytes()
    if hashlib.sha256(raw).hexdigest()!=SHA: raise ValueError('frozen dataset digest mismatch')
    cases=[json.loads(line) for line in raw.splitlines() if line.strip()]
    if len(cases)!=40 or any(x.get('review_status')!='verified' for x in cases): raise ValueError('dataset incomplete or unverified')
    settings=load_model_settings(); spec=settings.select('qwen-bailian')
    if spec.model!='qwen4-35b-a3b': raise ValueError('model changed')
    model_settings=answer_model_settings(settings,model_id=spec.id,output_tokens=2048,declared_provider_max_output=65536)
    engine=create_async_engine(async_engine.url.set(database='s05_eval_20261207'))
    sessions=async_sessionmaker(engine,expire_on_commit=False)
    cfg=IndexSettings.model_validate_json((ROOT/'docs/s02/real-index-config-v2.json').read_text())
    budget=CallBudget(HERE/'agent-live-journal.jsonl',max_calls=448,max_cost='2.38',input_price='0.4',output_price='2.4',input_reserve=8192,output_reserve=2048,model_id=spec.id)
    manager=guarded_manager(model_settings,budget)
    fd=os.open(HERE/'agent-live-private.jsonl',os.O_WRONLY|os.O_CREAT|os.O_EXCL,0o600)
    try:
        with os.fdopen(fd,'w',encoding='utf8') as out:
            def emit(x): out.write(json.dumps(x,ensure_ascii=False,default=str)+'\n'); out.flush(); os.fsync(out.fileno())
            emit({'kind':'config','model':spec.model,'model_id':spec.id,'dataset_sha256':SHA,'database':'s05_eval_20261207','index_version':cfg.version,'max_calls':448,'previous_smoke_calls':2,'reservation_cap_cny':2.38,'previous_smoke_reserved_cny':0.8026304,'provider_account_cap_confirmed_by_user':True,'input_price_cny_million':0.4,'output_price_cny_million':2.4,'input_reserve':8192,'output_reserve':2048,'temperature':'provider/project default; not explicitly fixed','retries':0,'method_order':'rotated by task index','scoring':'historical heuristic; provisional, manual verification required'})
            async with open_search(cfg,sessions,str(ROOT/'.runtime/s01-models/bge-reranker-base'),manager=manager) as search:
                ids=sorted({e['evidence_id'] for case in cases for e in case.get('evidence',[])})
                store=search.retrieval.branches.store
                points=await asyncio.to_thread(store.client.retrieve,store.collection,ids=ids,with_payload=True)
                valid=await search.retrieval.validator.valid_points(points)
                if {str(point.id) for point in valid} != set(ids): raise ValueError('agent labels are missing or stale in isolated database')
                emit({'kind':'preflight','expected_points':len(ids),'valid_points':len(valid)})
                source=NewsSource(sessions,legacy_manifest=json.loads(cfg.legacy_manifest.read_text()))
                service=AgentService(sessions,manager,search,source,model_id=spec.id)
                async with sessions.begin() as s:
                    user=User(username='b2'+uuid4().hex[:20],password='x',phone=str(10000000000+uuid4().int%90000000000))
                    s.add(user); await s.flush(); user_id=user.id; token=await user_crud.create_token(s,user_id)
                async with sessions() as s:
                    count=int(await s.scalar(select(func.count(News.id))) or 0)
                    views=int(await s.scalar(select(func.coalesce(func.sum(News.views),0))) or 0)
                    march=int(await s.scalar(select(func.count(News.id)).where(News.publish_time>='2024-03-01',News.publish_time<'2024-04-01')) or 0)
                expected={'s07-31':str(count),'s07-32':'category_id','s07-33':str(views),'s07-34':'month','s07-35':str(march)}
                for i,case in enumerate(cases):
                    for j in range(3):
                        method,force=MODES[(i+j)%3]
                        row={'kind':'task','id':case['id'],'category':case['category'],'split':case['split'],'method':method}
                        if budget.stopped or budget.calls>=budget.max_calls:
                            row.update(status='skipped',reason='budget_stopped',success=None); emit(row); continue
                        before_calls=budget.calls; offset=os.path.getsize(HERE/'agent-live-journal.jsonl'); started=time.perf_counter()
                        try:
                            conversation=await ConversationStore(sessions).create(user_id,f"b2-{case['id']}-{method}",spec.id)
                            result=await service.answer(token,conversation,{'question':case['question'],'mode':'auto'},force_route=force)
                        except Exception as exc:
                            result={'status':'exception','error':type(exc).__name__}
                        answer=result.get('answer') or ''; status=result.get('status')
                        if not case['answerable']: success=status=='insufficient' or any(k in answer for k in ('未披露','未提供','无法确定','没有披露'))
                        elif case['category']=='stats': success=status=='complete' and expected[case['id']] in answer
                        else: success=fact_hit(answer,case['reference_answer'])
                        with open(HERE/'agent-live-journal.jsonl',encoding='utf8') as journal:
                            journal.seek(offset); events=[json.loads(line) for line in journal if line.strip()]
                        usages=[e for e in events if 'input_tokens' in e]
                        unknown=any(e.get('usage')=='unknown' for e in events)
                        trace=result.get('tool_trace') or []
                        used=[t.get('tool') for t in trace]
                        expected_tools=case.get('expected_tools') or []
                        tool_ok=None if force=='rag' else all(t in used for t in expected_tools)
                        invalid=sum(1 for t in trace if t.get('status') in {'rejected','error'})
                        termination_ok=(status in {'complete','partial'}) if case['answerable'] else status=='insufficient'
                        row.update(used_tools=used,tool_selection_ok=tool_ok,invalid_calls=invalid,termination_ok=termination_ok,status=status,success=bool(success),answer=answer,tool_trace=trace,route=result.get('route'),budget=result.get('budget'),error=result.get('error'),elapsed_seconds=time.perf_counter()-started,calls=budget.calls-before_calls,input_tokens=sum(e['input_tokens'] for e in usages) if usages and not unknown else None,output_tokens=sum(e['output_tokens'] for e in usages) if usages and not unknown else None,usage_unknown=unknown or (budget.calls>before_calls and not usages),reserved_total_cny=str(budget.reserved))
                        emit(row)
                        print(json.dumps({'id':case['id'],'method':method,'status':status,'calls_total':budget.calls,'budget_stopped':budget.stopped},ensure_ascii=False),flush=True)
    finally:
        budget.close(); await engine.dispose(); await async_engine.dispose()

if __name__=='__main__': asyncio.run(main())
