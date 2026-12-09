"""Read-only check of every existing news record against the active Qdrant index."""
import asyncio,json,sys
from pathlib import Path
sys.path.insert(0,str(Path(__file__).resolve().parents[2]))
from sqlalchemy import select
from config.db_conf import async_engine,AsyncSessionLocal
from config.index_conf import IndexSettings
from models.news import News
from services.indexing.source import NewsSource
from services.indexing.queue import TaskQueue
from services.indexing.engine import Indexer
from services.rag.vector_store import VectorStore
async def main():
 root=Path(__file__).resolve().parents[3]
 cfg=IndexSettings.model_validate_json((root/'docs/s02/real-index-config-v2.json').read_text()); identity=await asyncio.to_thread(cfg.identity)
 store=VectorStore(cfg.qdrant_url,cfg.version,identity=identity,alias=cfg.alias)
 try:
  source=NewsSource(AsyncSessionLocal,legacy_manifest=json.loads(cfg.legacy_manifest.read_text()))
  idx=Indexer(source,TaskQueue(AsyncSessionLocal,store.collection,cfg.alias),None,None,store)
  offset=None; points=[]
  while True:
   page,offset=await asyncio.to_thread(store.client.scroll,store.collection,offset=offset,limit=128,with_payload=True,with_vectors=False); points.extend(page)
   if offset is None: break
  valid=await idx.valid_points(points)
  async with AsyncSessionLocal() as s: ids=set((await s.scalars(select(News.id))).all())
  valid_ids={p.payload['news_id'] for p in valid}
  print(json.dumps({'points_scanned':len(points),'valid_points':len(valid),'news_count':len(ids),'news_with_current_valid_point':len(valid_ids & ids),'news_missing_valid_point':len(ids-valid_ids),'extra_news_ids':len(valid_ids-ids),'limitations':'Only checks current revision and index state; not semantic content completeness.'}))
 finally: store.close(); await async_engine.dispose()
if __name__=='__main__': asyncio.run(main())
