"""Read-only checks of local database, Qdrant alias and frozen labels (no model/LLM calls)."""
import asyncio, hashlib, json, os, sys
from pathlib import Path
sys.path.insert(0,str(Path(__file__).resolve().parents[2]))
from sqlalchemy import func, select
from config.db_conf import async_engine, AsyncSessionLocal, DB_NAME
from config.index_conf import IndexSettings
from models.news import News
from services.rag.vector_store import VectorStore
from services.indexing.source import NewsSource
from services.indexing.queue import TaskQueue
from services.indexing.engine import Indexer
from evaluation.dataset import validate_dataset

async def main():
    root=Path(__file__).resolve().parents[3]
    data=root/'docs/s05/frozen-first-batch.jsonl'
    cases=validate_dataset([json.loads(x) for x in data.read_text().splitlines()],require_verified=True)
    cfg=IndexSettings.model_validate_json((root/'docs/s02/real-index-config-v2.json').read_text())
    identity=await asyncio.to_thread(cfg.identity)
    store=VectorStore(cfg.qdrant_url,cfg.version,identity=identity,alias=cfg.alias)
    try:
        await asyncio.to_thread(store.check_active)
        collection=await asyncio.to_thread(store.client.get_collection,store.collection)
        async with AsyncSessionLocal() as s:
            n=await s.scalar(select(func.count(News.id)))
        source=NewsSource(AsyncSessionLocal,legacy_manifest=json.loads(cfg.legacy_manifest.read_text()))
        idx=Indexer(source,TaskQueue(AsyncSessionLocal,store.collection,cfg.alias),None,None,store)
        points=await asyncio.to_thread(store.client.retrieve,store.collection,ids=[e.evidence_id for c in cases for e in c.evidence],with_payload=True)
        valid=await idx.valid_points(points)
        print(json.dumps({'database':DB_NAME,'news_count':n,'collection':store.collection,'alias':cfg.alias,'index_version':cfg.version,'points_count':collection.points_count,'dataset_sha256':hashlib.sha256(data.read_bytes()).hexdigest(),'cases':len(cases),'review_status_counts':{'verified':sum(c.review_status=='verified' for c in cases)},'labeled_points':sum(len(c.evidence) for c in cases),'points_found':len(points),'points_current':len(valid),'expected_pipeline_identity':identity,'status':'ok' if len(valid)==sum(len(c.evidence) for c in cases) else 'labels_not_current'},ensure_ascii=False))
    finally:
        store.close(); await async_engine.dispose()

if __name__=='__main__': asyncio.run(main())
