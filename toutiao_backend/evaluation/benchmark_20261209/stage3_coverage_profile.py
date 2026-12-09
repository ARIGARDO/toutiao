"""Profile current real coverage scan; no mutation, no LLM or local inference."""
import argparse, asyncio, json, os, sys, time
from pathlib import Path
sys.path.insert(0,str(Path(__file__).resolve().parents[2]))
from config.db_conf import AsyncSessionLocal,async_engine
from config.index_conf import IndexSettings
from services.rag.search import open_search

async def main():
 parser=argparse.ArgumentParser(); parser.add_argument('--output',required=True); args=parser.parse_args()
 root=Path(__file__).resolve().parents[3]
 cfg=IndexSettings.model_validate_json((root/'docs/s02/real-index-config-v2.json').read_text())
 fd=os.open(args.output,os.O_CREAT|os.O_EXCL|os.O_WRONLY,0o600)
 try:
  with os.fdopen(fd,'w') as out:
   async with open_search(cfg,AsyncSessionLocal,str(root/'.runtime/s01-models/bge-reranker-base')) as search:
    v=search.retrieval.validator; client=v.store.client; source=v.source
    orig_scroll=client.scroll; orig_valid=v.valid_points; orig_read=source.read_many
    current={}
    def scroll(*a,**kw):
     t=time.perf_counter()
     try:return orig_scroll(*a,**kw)
     finally:current['scroll_seconds']+=time.perf_counter()-t;current['scroll_calls']+=1
    async def valid(*a,**kw):
     t=time.perf_counter()
     try:return await orig_valid(*a,**kw)
     finally:current['valid_seconds']+=time.perf_counter()-t;current['valid_calls']+=1
    async def read(*a,**kw):
     t=time.perf_counter()
     try:return await orig_read(*a,**kw)
     finally:current['source_read_seconds']+=time.perf_counter()-t;current['source_read_calls']+=1
    client.scroll=scroll;v.valid_points=valid;source.read_many=read
    for i in range(-3,30):
     current.update(scroll_seconds=0.,valid_seconds=0.,source_read_seconds=0.,scroll_calls=0,valid_calls=0,source_read_calls=0)
     started=time.perf_counter()
     try:
      low,high=await search.coverage(); status='ok';error=None
     except Exception as e: low=high=None;status='error';error=type(e).__name__
     row={'iteration':i,'warmup':i<0,'status':status,'error':error,'total_seconds':time.perf_counter()-started,**current,'start':low.isoformat() if low else None,'end':high.isoformat() if high else None}
     out.write(json.dumps(row)+'\n');out.flush()
 finally: await async_engine.dispose()
if __name__=='__main__':asyncio.run(main())
