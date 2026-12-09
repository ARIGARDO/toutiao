"""Read-only live retrieval benchmark on frozen reviewed labels. No LLM calls."""
import argparse, asyncio, hashlib, json, os, platform, sys, time
from datetime import datetime, timezone
from pathlib import Path
sys.path.insert(0,str(Path(__file__).resolve().parents[2]))
from config.db_conf import AsyncSessionLocal, async_engine
from config.index_conf import IndexSettings
from evaluation.dataset import validate_dataset
from evaluation.metrics import ranking_metrics
from services.rag.context import ContextBuilder
from services.rag.search import open_search

MODES=('dense','bm25','hybrid','hybrid_rerank')
EXPECTED='5b066babe3d82c748a6e5473f34c997e8d7c0677e5b0a9e686ba2579a0b198e8'

async def main():
    p=argparse.ArgumentParser(); p.add_argument('--output',required=True); p.add_argument('--repeats',type=int,default=30); p.add_argument('--warmups',type=int,default=1); args=p.parse_args()
    if args.repeats<1 or args.warmups<1: p.error('positive repeats and warmups required')
    root=Path(__file__).resolve().parents[3]
    source=root/'docs/s05/mvp-single-frozen.jsonl'; b=source.read_bytes()
    if hashlib.sha256(b).hexdigest()!=EXPECTED: raise ValueError('frozen dataset hash mismatch')
    cases=validate_dataset([json.loads(l) for l in b.decode().splitlines()],require_verified=True)
    if any(c.time_condition for c in cases): raise ValueError('time_condition mapping unverified')
    cfg=IndexSettings.model_validate_json((root/'docs/s02/real-index-config-v2.json').read_text())
    reranker=root/'.runtime/s01-models/bge-reranker-base'
    start=time.perf_counter()
    fd=os.open(args.output,os.O_CREAT|os.O_EXCL|os.O_WRONLY,0o600)
    with os.fdopen(fd,'w',encoding='utf8') as out:
        def emit(row): out.write(json.dumps(row,ensure_ascii=False,allow_nan=False)+'\n'); out.flush()
        emit({'kind':'config','dataset_sha256':EXPECTED,'cases':len(cases),'index_version':cfg.version,'rewrite':False,'top_k':5,'warmup_rounds':args.warmups,'measurement_rounds':args.repeats,'measurement_schedule':'one query per round cycling all cases; every mode per round','modes':MODES,'context_budget':2000,'reference_now':'2026-12-07T00:00:00+00:00','python':platform.python_version(),'platform':platform.platform()})
        try:
            async with open_search(cfg,AsyncSessionLocal,str(reranker)) as search:
                init=time.perf_counter()-start
                ids=sorted({e.evidence_id for case in cases for e in case.evidence})
                store=search.retrieval.branches.store
                points=await asyncio.to_thread(store.client.retrieve,store.collection,ids=ids,with_payload=True)
                valid=await search.retrieval.validator.valid_points(points)
                if {str(p.id) for p in valid} != set(ids): raise ValueError('frozen evidence missing or stale')
                emit({'kind':'preflight','expected_points':len(ids),'valid_points':len(valid)})
                embed=search.retrieval.branches.embedding
                original=embed.infer
                measurement={}
                async def infer(inputs):
                    t=time.perf_counter()
                    try: return await original(inputs)
                    finally: measurement['query_encode_seconds']=time.perf_counter()-t
                embed.infer=infer
                context=ContextBuilder(search.retrieval.validator)
                emit({'kind':'init','open_search_seconds':init,'note':'local models load lazily during first inference; initialization is not full cold load'})
                for i in range(-args.warmups,args.repeats):
                    for j,case in enumerate(cases):
                        if i >= 0 and j != i % len(cases):
                            continue
                        for m in range(len(MODES)):
                            mode=MODES[(m+j+i)%len(MODES)]; measurement.clear(); t=time.perf_counter()
                            row={'kind':'measurement','round':i,'warmup':i<0,'id':case.id,'category':case.category,'split':case.split,'mode':mode}
                            try:
                                result=await search.search(case.question,now=datetime(2026,12,7,tzinfo=timezone.utc),mode=mode,top_k=5,rewrite=False,include_criteria=True)
                                elapsed=time.perf_counter()-t
                                evidence=result.get('evidence') or []
                                labels={str(e.news_id):max(e.grade,0) for e in case.evidence}
                                rankings=[str(e['payload']['news_id']) for e in evidence]
                                stat=ranking_metrics(rankings,labels,5) if result.get('status') in ('ok','no_evidence') else None
                                row.update(status=result.get('status'),reason=result.get('reason'),strategy=result.get('strategy'),warnings=result.get('warnings',[]),elapsed_seconds=elapsed,coverage_seconds=result.get('coverage_seconds'),timings=result.get('timings',{}),query_encode_seconds=measurement.get('query_encode_seconds'),news_ids=rankings,evidence_ids=[e['id'] for e in evidence],metrics=stat,embedding_device=embed.device,reranker_device=search.retrieval.reranker.device,model_fallback=search.retrieval.reranker.fallback_reason or embed.fallback_reason)
                                context_start=time.perf_counter()
                                try:
                                    spans=await context.build(evidence,criteria=result.get('_criteria'),budget=2000)
                                    row.update(context_seconds=time.perf_counter()-context_start,context_status='ok',context_count=len(spans))
                                except Exception as exc:
                                    row.update(context_seconds=time.perf_counter()-context_start,context_status='error',context_error=type(exc).__name__)
                            except Exception as exc:
                                row.update(status='error',error=type(exc).__name__,elapsed_seconds=time.perf_counter()-t)
                            emit(row)
                    print(json.dumps({'completed_round':i,'warmup':i<0},ensure_ascii=False),flush=True)
        finally:
            await async_engine.dispose()

if __name__=='__main__': asyncio.run(main())
