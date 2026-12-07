"""S06 真实 MySQL/Qdrant 工具与图集成（假模型控制决策，真实检索/统计/原文）。"""
import asyncio
import os
import unittest
from types import SimpleNamespace
from uuid import uuid4

from sqlalchemy import func, select

from config.db_conf import async_engine
from config.index_conf import IndexSettings
from config.llm_conf import load_model_settings
from models.news import News
from services.agent.graph import AgentRunner
from services.agent.service import AgentService
from services.agent.tools import ToolContext, build_default_registry
from services.llm import Generation
from services.rag.generation import AnswerDraft
from services.rag.search import open_search
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

ROOT = __import__('pathlib').Path(__file__).resolve().parents[2]


def _manager(decisions, answer='回答 [E1]'):
    class FakeManager:
        def __init__(self):
            self.decisions = list(decisions)
            self.answer = answer
            self.settings = SimpleNamespace(select=lambda mid: SimpleNamespace(
                id='agnes-flash', capabilities=SimpleNamespace(tools=True, structured_output=True,
                                                               context_window=8192),
                max_output_tokens=2048))

        async def tool_call(self, messages, tools, model_id=None):
            calls = self.decisions.pop(0) if self.decisions else []
            return Generation('agnes-flash', 'r', '', {'input_tokens': 10, 'output_tokens': 5,
                                                       'total_tokens': 15}, 'actual', None, tuple(calls))

        async def structured(self, messages, schema, model_id=None):
            return Generation('agnes-flash', 'r', 'ok', {'input_tokens': 10, 'output_tokens': 5,
                                                         'total_tokens': 15}, 'actual',
                              AnswerDraft(status='complete', answer=self.answer), ())
    return FakeManager()


@unittest.skipUnless(os.getenv('S06_AGENT_TESTS') == '1', 'isolated MySQL + Qdrant + Redis required')
class AgentIntegrationTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.engine = create_async_engine(async_engine.url.set(database=os.environ.get('S06_DB', 's05_eval_20261207')))
        self.sessions = async_sessionmaker(self.engine, expire_on_commit=False)
        self.config = IndexSettings.model_validate_json((ROOT / 'docs/s02/real-index-config-v2.json').read_text())
        self.stack = open_search(self.config, self.sessions, str(ROOT / '.runtime/s01-models/bge-reranker-base'))
        self.search = await self.stack.__aenter__()
        from services.indexing.source import NewsSource
        self.source = NewsSource(self.sessions, legacy_manifest=__import__('json').loads(self.config.legacy_manifest.read_text()))
        self.registry = build_default_registry(coordinator=self.search, source=self.source, sessions=self.sessions)

    async def asyncTearDown(self):
        await self.stack.__aexit__(None, None, None)
        await self.engine.dispose()

    async def test_search_tool_returns_real_evidence(self):
        result = await self.registry.execute('search_news', {'query': '大石峡水利枢纽最大坝高是多少'},
                                             ToolContext(user_id=1))
        self.assertEqual(result.status, 'ok')
        self.assertTrue(any(item['news_id'] == 102 for item in result.evidence))
        self.assertTrue(result.summary)

    async def test_detail_no_view_increment(self):
        async with self.sessions() as session:
            before = await session.scalar(select(News.views).where(News.id == 102))
        result = await self.registry.execute('news_detail', {'news_id': 102}, ToolContext(user_id=1))
        self.assertEqual(result.status, 'ok')
        self.assertEqual(result.data['news_id'], 102)
        self.assertTrue(result.data['revision'])
        async with self.sessions() as session:
            after = await session.scalar(select(News.views).where(News.id == 102))
        self.assertEqual(before, after)

    async def test_stats_match_database(self):
        count_result = await self.registry.execute('news_stats', {'metric': 'news_count'},
                                                    ToolContext(user_id=1))
        views_result = await self.registry.execute('news_stats', {'metric': 'views_total'},
                                                    ToolContext(user_id=1))
        async with self.sessions() as session:
            count = await session.scalar(select(func.count(News.id)))
            views = await session.scalar(select(func.coalesce(func.sum(News.views), 0)))
        self.assertEqual(count_result.data['result']['count'], int(count))
        self.assertEqual(views_result.data['result']['views_total'], int(views))
        self.assertIn('knowledge_base_only', count_result.data['criteria']['scope'])

    async def test_agent_graph_real_retrieval(self):
        manager = _manager([[{'name': 'search_news', 'args': {'query': '大石峡水利枢纽最大坝高'}}],
                            [{'name': 'search_news', 'args': {'query': '大石峡 世界纪录'}}],
                            []], answer='大石峡最大坝高247米 [E1]')
        runner = AgentRunner(manager=manager, registry=self.registry,
                             indexer=self.search.retrieval.validator, model_id='agnes-flash')
        outcome = await runner.run(question='大石峡水利枢纽的最大坝高和世界纪录是什么？', user_id=1)
        self.assertEqual(outcome.status, 'complete')
        self.assertGreaterEqual(len(outcome.tool_trace), 2)
        self.assertTrue(any(t['status'] == 'ok' for t in outcome.tool_trace))
        self.assertTrue(outcome.citations)

    async def test_service_stats_route(self):
        manager = _manager([])
        service = AgentService(self.sessions, manager, self.search, self.source, model_id='agnes-flash')
        async with self.sessions.begin() as session:
            from models.users import User
            user = User(username='agent-stats-' + uuid4().hex[:8], password='x', phone=str(100000 + uuid4().int % 900000))
            session.add(user); await session.flush(); user_id = user.id
        from crud import users as user_crud
        async with self.sessions.begin() as session:
            token = await user_crud.create_token(session, user_id)
        conversation = await service.store.create(user_id, 'agent-stats', 'agnes-flash')
        result = await service.answer(token, conversation, {'question': '知识库里一共有多少条新闻？'})
        self.assertEqual(result.get('route'), 'stats')
        self.assertEqual(result.get('status'), 'complete')
        self.assertIn('统计结果', result.get('answer') or '')

    async def test_service_rag_route(self):
        manager = _manager([], answer='由长征二号丁运载火箭发射 [E1]')
        service = AgentService(self.sessions, manager, self.search, self.source, model_id='agnes-flash')
        async with self.sessions.begin() as session:
            from models.users import User
            user = User(username='agent-rag-' + uuid4().hex[:8], password='x', phone=str(100000 + uuid4().int % 900000))
            session.add(user); await session.flush(); user_id = user.id
        from crud import users as user_crud
        async with self.sessions.begin() as session:
            token = await user_crud.create_token(session, user_id)
        conversation = await service.store.create(user_id, 'agent-rag', 'agnes-flash')
        result = await service.answer(token, conversation, {'question': '通信技术试验卫星十一号由哪种火箭发射？'})
        self.assertIn(result.get('route'), {'rag', 'agent'})
        self.assertEqual(result.get('status'), 'complete')

    async def test_r01_upgrade_after_insufficient_rag(self):
        """真实检索 + 假模型：标准 RAG 回答不足后升级一次 Agent 并复用证据。"""
        from services.llm import Generation
        from services.rag.generation import AnswerDraft

        class UpgradeManager:
            def __init__(self):
                self.structured_calls = 0
                self.settings = SimpleNamespace(select=lambda mid: SimpleNamespace(
                    id='agnes-flash', capabilities=SimpleNamespace(tools=True, structured_output=True,
                                                                   context_window=8192),
                    max_output_tokens=2048))

            async def tool_call(self, messages, tools, model_id=None):
                return Generation('agnes-flash', 'r', '', {'input_tokens': 10, 'output_tokens': 5,
                                                           'total_tokens': 15}, 'actual', None,
                                  ({'name': 'search_news', 'args': {'query': '大石峡 合同金额'}},))

            async def structured(self, messages, schema, model_id=None):
                self.structured_calls += 1
                if self.structured_calls == 1:
                    parsed = AnswerDraft(status='insufficient', answer='证据不足')
                else:
                    parsed = AnswerDraft(status='complete', answer='未披露合同金额 [E1]')
                return Generation('agnes-flash', 'r', 'ok', {'input_tokens': 10, 'output_tokens': 5,
                                                             'total_tokens': 15}, 'actual', parsed, ())

        manager = UpgradeManager()
        service = AgentService(self.sessions, manager, self.search, self.source, model_id='agnes-flash')
        async with self.sessions.begin() as session:
            from models.users import User
            user = User(username='agent-upgrade-' + uuid4().hex[:8], password='x',
                        phone=str(100000 + uuid4().int % 900000))
            session.add(user); await session.flush(); user_id = user.id
        from crud import users as user_crud
        async with self.sessions.begin() as session:
            token = await user_crud.create_token(session, user_id)
        conversation = await service.store.create(user_id, 'agent-upgrade', 'agnes-flash')
        result = await service.answer(token, conversation,
                                      {'question': '大石峡水利枢纽的合同金额详情有哪些', 'mode': 'auto'})
        self.assertEqual(result.get('route'), 'agent')
        self.assertEqual(result.get('route_reason'), 'evidence_gap_with_feasible_direction')
        self.assertTrue(result.get('tool_trace'))

    async def test_service_agent_route_commits_answer(self):
        manager = _manager([[{'name': 'search_news', 'args': {'query': '大石峡最大坝高'}}], []],
                           answer='最大坝高247米 [E1]')
        service = AgentService(self.sessions, manager, self.search, self.source, model_id='agnes-flash')
        async with self.sessions.begin() as session:
            from models.users import User
            user = User(username='agent-it-' + uuid4().hex[:8], password='x', phone=str(100000 + uuid4().int % 900000))
            session.add(user)
            await session.flush()
            user_id = user.id
        from crud import users as user_crud
        async with self.sessions.begin() as session:
            token = await user_crud.create_token(session, user_id)
        conversation = await service.store.create(user_id, 'agent-it', 'agnes-flash')
        result = await service.answer(token, conversation, {'question': '对比并说明大石峡水利枢纽的最大坝高',
                                                            'mode': 'auto'})
        self.assertIn(result.get('route'), {'agent', 'rag'})
        self.assertTrue(result.get('answer'))
