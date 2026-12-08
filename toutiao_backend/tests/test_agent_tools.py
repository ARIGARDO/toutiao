"""S06 工具契约：参数、范围、认证、长度与统计口径。"""
import unittest
from types import SimpleNamespace

from services.agent.tools import (NewsDetailArgs, NewsStatsArgs, SearchNewsArgs, ToolContext,
                                  ToolRegistry, build_default_registry)


class FakeCoordinator:
    def __init__(self):
        self.calls = []

    async def search(self, query, *, now, mode='hybrid_rerank', top_k=5, news_id=None,
                     category_id=None, rewrite=False):
        self.calls.append({'query': query, 'top_k': top_k, 'news_id': news_id,
                           'category_id': category_id, 'mode': mode, 'rewrite': rewrite})
        return {'status': 'ok', 'index_version': 'v1', 'strategy': mode,
                'evidence': [{'id': 'p1', 'payload': {
                    'news_id': 1, 'title': '标题', 'publish_time': '2024-01-01T00:00:00+00:00',
                    'text': '正文', 'clean_start': 0, 'clean_end': 2,
                    'source_revision': 'a' * 64, 'index_version': 'v1', 'source_spans': [[0, 1], [1, 2]]}}]}


class FakeSource:
    def __init__(self, doc=None):
        self.doc = doc

    async def read(self, news_id):
        if self.doc is None or news_id != self.doc.news_id:
            return None
        return self.doc


class FakeSessions:
    def __call__(self):
        raise AssertionError('stats session should not be used in unit tests')


def _registry(coordinator=None, source=None):
    from services.agent.tools import NewsDetailTool, SearchNewsTool
    registry = ToolRegistry()
    registry.register(SearchNewsTool(coordinator or FakeCoordinator()))
    registry.register(NewsDetailTool(source or FakeSource()))
    return registry


class ToolContractTests(unittest.IsolatedAsyncioTestCase):
    async def test_unknown_tool_rejected(self):
        result = await _registry().execute('drop_table', {}, ToolContext(user_id=1))
        self.assertEqual(result.status, 'rejected')
        self.assertEqual(result.error_code, 'unknown_tool')

    async def test_invalid_arguments_rejected(self):
        registry = _registry()
        for args in ({}, {'query': ''}, {'query': 'x' * 501}, {'query': 'x', 'top_k': 9},
                     {'query': 'x', 'extra': 1}):
            result = await registry.execute('search_news', args, ToolContext(user_id=1))
            self.assertEqual(result.status, 'rejected')
            self.assertEqual(result.error_code, 'invalid_arguments')

    async def test_unauthenticated_rejected(self):
        result = await _registry().execute('search_news', {'query': 'q'}, ToolContext(user_id=0))
        self.assertEqual(result.status, 'rejected')
        self.assertEqual(result.error_code, 'unauthenticated')

    async def test_search_scope_is_backend_injected(self):
        coordinator = FakeCoordinator()
        registry = _registry(coordinator)
        await registry.execute('search_news', {'query': 'q'}, ToolContext(user_id=1, news_id=7))
        self.assertEqual(coordinator.calls[0]['news_id'], 7)
        self.assertFalse(coordinator.calls[0]['rewrite'])

    async def test_detail_scope_violation(self):
        source = FakeSource(SimpleNamespace(news_id=9, title='t', clean=SimpleNamespace(text='x', spans=()),
                                            revision='a' * 64, publish_time=None, category_id=1))
        result = await _registry(source=source).execute('news_detail', {'news_id': 9},
                                                         ToolContext(user_id=1, news_id=7))
        self.assertEqual(result.status, 'rejected')
        self.assertEqual(result.error_code, 'scope_violation')

    async def test_detail_cannot_escape_original_time_scope(self):
        from datetime import datetime, timezone
        from services.rag.temporal import TimeConstraint
        doc=SimpleNamespace(news_id=9,title='旧新闻',clean=SimpleNamespace(text='原文',spans=((0,1),(1,2))),
            revision='b'*64,publish_time=datetime(2025,9,1,tzinfo=timezone.utc),category_id=1)
        scope=TimeConstraint('publication',datetime(2026,12,1,tzinfo=timezone.utc),datetime(2026,12,9,tzinfo=timezone.utc))
        result=await _registry(source=FakeSource(doc)).execute('news_detail',{'news_id':9},
            ToolContext(user_id=1,publication_scope=scope))
        self.assertEqual(result.status,'rejected')
        self.assertEqual(result.error_code,'scope_violation')

    async def test_stats_honours_backend_category_scope(self):
        from services.agent.tools import NewsStatsTool, NewsStatsArgs
        tool=NewsStatsTool(FakeSessions())
        clauses=tool._filters(NewsStatsArgs(metric='news_count'),ToolContext(user_id=1,category_id=7))
        self.assertEqual(len(clauses),1)
        self.assertEqual(clauses[0].right.value,7)

    async def test_detail_not_found(self):
        result = await _registry().execute('news_detail', {'news_id': 999}, ToolContext(user_id=1))
        self.assertEqual(result.status, 'not_found')

    async def test_detail_no_view_increment(self):
        doc = SimpleNamespace(news_id=9, title='标题', clean=SimpleNamespace(text='原文', spans=((0, 1), (1, 2))),
                              revision='b' * 64, publish_time=None, category_id=1)
        result = await _registry(source=FakeSource(doc)).execute('news_detail', {'news_id': 9},
                                                                  ToolContext(user_id=1))
        self.assertEqual(result.status, 'ok')
        self.assertEqual(result.data['revision'], 'b' * 64)
        self.assertNotIn('views', result.data)

    async def test_stats_scope_and_args(self):
        from services.agent.tools import NewsStatsTool
        registry = ToolRegistry()
        registry.register(NewsStatsTool(FakeSessions()))
        result = await registry.execute('news_stats', {'metric': 'news_count'},
                                        ToolContext(user_id=1, news_id=3))
        self.assertEqual(result.status, 'rejected')
        self.assertEqual(result.error_code, 'scope_violation')
        result = await registry.execute('news_stats', {'metric': 'arbitrary_sql'},
                                        ToolContext(user_id=1))
        self.assertEqual(result.status, 'rejected')
        result = await registry.execute('news_stats', {'metric': 'news_count', 'date_from': '2024-02-01',
                                                       'date_to': '2024-01-01'}, ToolContext(user_id=1))
        self.assertEqual(result.status, 'rejected')
        self.assertEqual(result.error_code, 'invalid_time_range')

    async def test_tool_specs_are_strict_models(self):
        registry = build_default_registry(coordinator=FakeCoordinator(), source=FakeSource(), sessions=FakeSessions())
        names = registry.names()
        self.assertEqual(set(names), {'search_news', 'news_detail', 'news_stats'})
        self.assertEqual([spec.__name__ for spec in registry.specs()],
                         ['SearchNewsArgs', 'NewsDetailArgs', 'NewsStatsArgs'])


class ToolModelTests(unittest.TestCase):
    def test_search_args_bounds(self):
        self.assertEqual(SearchNewsArgs(query='q').top_k, 5)
        with self.assertRaises(Exception):
            SearchNewsArgs(query='q', top_k=0)

    def test_stats_enum(self):
        self.assertEqual(NewsStatsArgs(metric='news_count').metric, 'news_count')
        with self.assertRaises(Exception):
            NewsStatsArgs(metric='select *')
