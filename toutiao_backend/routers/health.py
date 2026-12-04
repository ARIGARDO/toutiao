"""Bounded, secret-free probes; AI readiness does not gate news availability."""
import asyncio
import os
from pathlib import Path
import httpx
from fastapi import APIRouter
from fastapi.responses import JSONResponse
from sqlalchemy import text
from config.cache_conf import redis_client
from config.db_conf import AsyncSessionLocal
from config.index_conf import IndexSettings

router = APIRouter(tags=['health'])

async def news_probe():
    async with AsyncSessionLocal() as session:
        # Connectivity alone does not imply the news API schema exists.
        await session.execute(text('SELECT id FROM news LIMIT 0'))
        await session.execute(text('SELECT id FROM news_category LIMIT 0'))

async def redis_probe():
    if not await redis_client.ping():
        raise RuntimeError('redis unavailable')

async def vector_probe():
    path = os.environ.get('AI_INDEX_CONFIG')
    if not path:
        raise RuntimeError('index configuration unavailable')
    config = IndexSettings.model_validate_json(Path(path).read_text(encoding='utf-8'))
    async with httpx.AsyncClient(timeout=2.0, trust_env=False) as client:
        response = await client.get(config.qdrant_url.rstrip('/') + '/readyz')
        response.raise_for_status()

async def probe(fn):
    try:
        await asyncio.wait_for(fn(), timeout=3)
        return 'ok'
    except Exception:
        return 'unavailable'

@router.get('/health/live')
async def live():
    return {'status': 'ok'}

@router.get('/health/ready')
async def ready():
    news, redis, qdrant = await asyncio.gather(probe(news_probe), probe(redis_probe), probe(vector_probe))
    result = {'news': news, 'ai_dependencies': {'redis': redis, 'qdrant': qdrant}, 'ai_model': 'not_checked'}
    return JSONResponse(result, status_code=200 if news == 'ok' else 503)
