"""S02 standalone build, reconcile, Worker and additive schema initialization."""
import argparse
import asyncio
import json
from pathlib import Path
import sys
import resource
from time import perf_counter

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from config.db_conf import async_engine, AsyncSessionLocal
from config.index_conf import IndexSettings
from models.index_task import IndexBase
from services.rag.local_models import LocalModel
from services.rag.chunking import Chunker
from services.rag.vector_store import VectorStore
from services.indexing.source import NewsSource
from services.indexing.queue import TaskQueue
from services.indexing.engine import Indexer


async def run(args):
    config = IndexSettings.model_validate_json(Path(args.config).read_text())
    if args.command == "init":
        async with async_engine.begin() as connection:
            await connection.run_sync(IndexBase.metadata.create_all)
        return {"schema": "additive indexing tables initialized"}
    started = perf_counter()
    identity = await asyncio.to_thread(config.identity)
    model = LocalModel(config.embedding_path, device=config.device)
    store = VectorStore(config.qdrant_url, config.version, identity=identity, alias=config.alias)
    try:
        if args.command == "recover":
            queue = TaskQueue(AsyncSessionLocal, store.collection, config.alias)
            await queue.initialize()
            await Indexer(None, queue, None, None, store).recover_maintenance()
            return {"maintenance": "recovered to last DB-confirmed alias"}
        tokenizer = await asyncio.to_thread(lambda: model.tokenizer)
        source = NewsSource(AsyncSessionLocal, legacy_manifest=json.loads(config.legacy_manifest.read_text()) if config.legacy_manifest else None)
        queue = TaskQueue(AsyncSessionLocal, store.collection, config.alias)
        await queue.initialize()
        worker = Indexer(source, queue, Chunker(tokenizer), model, store)
        if args.command == "build":
            result = await worker.rebuild()
        elif args.command == "reconcile":
            result = {"queued": await worker.reconcile()}
        elif args.command == "import":
            if not args.input:
                raise ValueError("--input required")
            records = json.loads(Path(args.input).read_text())
            from services.indexing.importer import import_records
            async with AsyncSessionLocal() as session:
                count = await import_records(session, records, store.collection, config.alias,
                                             reserved_legacy_ids={int(key) for key in source.legacy})
                if args.apply:
                    await session.commit()
                else:
                    await session.rollback()
            result = {"validated": count, "applied": args.apply}
        elif args.command == "retry":
            if args.news_id is None:
                raise ValueError("--news-id required")
            await queue.retry(args.news_id)
            result = {"retry_queued": args.news_id}
        else:
            processed = 0
            while True:
                try:
                    found = await worker.process_one()
                except Exception:
                    if args.once:
                        raise
                    await asyncio.sleep(1)
                    continue
                processed += int(found)
                if args.once:
                    break
                if not found:
                    await asyncio.sleep(1)
            result = {"processed": processed}
        result.update(device=model.device, fallback_reason=model.fallback_reason,
                      elapsed_seconds=perf_counter() - started,
                      process_peak_rss_bytes=resource.getrusage(resource.RUSAGE_SELF).ru_maxrss,
                      pipeline_identity=identity, collection=store.collection)
        return result
    finally:
        await asyncio.to_thread(model.close)
        await asyncio.to_thread(store.close)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("command", choices=["init", "build", "reconcile", "worker", "retry", "recover", "import"])
    parser.add_argument("--config", required=True)
    parser.add_argument("--news-id", type=int)
    parser.add_argument("--once", action="store_true")
    parser.add_argument("--input")
    parser.add_argument("--apply", action="store_true", help="Commit imported new rows and outbox together")
    args = parser.parse_args()

    async def execute():
        try:
            return await run(args)
        finally:
            await async_engine.dispose()
    print(json.dumps(asyncio.run(execute()), ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
