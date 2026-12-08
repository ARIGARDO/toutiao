"""Lazy shared search lifecycle for authenticated AI requests."""
import asyncio
import json
import os
from contextlib import AsyncExitStack
from pathlib import Path
from config.index_conf import IndexSettings
from config.llm_conf import load_model_settings
from config.db_conf import AsyncSessionLocal
from config.cache_conf import redis_client
from services.answer import AnswerService
from services.agent.service import AgentService
from services.indexing.source import NewsSource
from services.llm import ModelManager
from services.rag.search import open_search
from .execution import ChatExecution
from .limits import ChatLimiter
from .requests import RequestStore


class ChatRuntime:
    def __init__(self):
        self.lock=asyncio.Lock()
        self.stack=None
        self.value=None
        self.agents={}
        self.answer_manager=None
        self.search=None
        self.settings=None
        self.manager=None
        self.config=None

    async def get(self):
        async with self.lock:
            if self.value is not None: return self.value
            index_path=os.environ.get('AI_INDEX_CONFIG')
            reranker_path=os.environ.get('AI_RERANKER_PATH')
            if not index_path or not reranker_path: raise RuntimeError('AI runtime configuration missing')
            config=IndexSettings.model_validate_json(Path(index_path).read_text(encoding='utf-8'))
            settings=load_model_settings()
            manager=ModelManager(settings)
            answer_manager=ModelManager(settings)
            stack=AsyncExitStack()
            try:
                search=await stack.enter_async_context(open_search(config,AsyncSessionLocal,reranker_path,manager=manager))
            except BaseException:
                await stack.aclose()
                raise
            self.stack=stack
            self.search=search
            self.settings=settings
            self.manager=manager
            self.answer_manager=answer_manager
            self.config=config
            self.value=(ChatExecution(RequestStore(AsyncSessionLocal),ChatLimiter(redis_client)),
                        AnswerService(AsyncSessionLocal,manager,search,answer_manager=answer_manager))
            self.agents={}
            return self.value

    async def get_agent(self, model_id=None):
        """Agent service shares the same search lifecycle, model config and DB sessions."""
        await self.get()
        async with self.lock:
            model_id=self.settings.select(model_id).id
            if model_id not in self.agents:
                legacy = json.loads(self.config.legacy_manifest.read_text()) if self.config.legacy_manifest else None
                source = NewsSource(AsyncSessionLocal, legacy_manifest=legacy)
                self.agents[model_id] = AgentService(AsyncSessionLocal, self.manager, self.search, source,
                                                     model_id=model_id, answer_manager=self.answer_manager)
            return self.agents[model_id]

    async def close(self):
        async with self.lock:
            stack=self.stack
            self.stack=None
            self.value=None
            self.agents={}
            if stack is not None: await stack.aclose()


runtime=ChatRuntime()
