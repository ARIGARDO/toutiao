from datetime import datetime, timezone
from types import SimpleNamespace
from unittest import IsolatedAsyncioTestCase
from unittest.mock import AsyncMock
from zoneinfo import ZoneInfo
from services.rag.search import SearchCoordinator
from services.rag.query_analysis import Rewrite

NOW = datetime(2026, 12, 2, 15, tzinfo=ZoneInfo('Asia/Shanghai'))


class CoordinatorTests(IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.retrieval = SimpleNamespace(search=AsyncMock(return_value={
            'status':'no_evidence', 'evidence':[]}))
        self.manager = SimpleNamespace(structured=AsyncMock(return_value=SimpleNamespace(
            structured=Rewrite(query='2023年报道 星海 A123 芯片'))))
        self.coordinator = SearchCoordinator(self.retrieval, manager=self.manager)
        self.coordinator.coverage = AsyncMock(return_value=(datetime(2020,1,1,tzinfo=timezone.utc),
                                                           datetime(2025,12,1,tzinfo=timezone.utc)))

    async def test_original_constraints_and_bounded_original_fallback(self):
        result = await self.coordinator.search('2023年报道 星海 A123', now=NOW, rewrite=True,
                                               news_id=3, category_id=2)
        self.assertEqual(result['retrieval_count'], 2)
        self.assertEqual([item['query_source'] for item in result['attempts']], ['rewritten', 'original'])
        calls = self.retrieval.search.await_args_list
        self.assertEqual(calls[1].args[0], '2023年报道 星海 A123')
        self.assertEqual(calls[0].kwargs['criteria'], calls[1].kwargs['criteria'])
        fields = {item.key: item for item in calls[0].kwargs['criteria'].must}
        self.assertEqual(fields['news_id'].match.value, 3)
        self.assertEqual(fields['category_id'].match.value, 2)
        self.assertEqual(fields['publish_time'].range.gte, datetime(2022,12,31,16,tzinfo=timezone.utc))
        self.assertEqual(fields['publish_time'].range.lt, datetime(2023,12,31,16,tzinfo=timezone.utc))

    async def test_unclear_date_semantics_still_searches_without_publication_filter(self):
        from services.rag.temporal import TimeMeaning
        self.manager.structured.return_value=SimpleNamespace(structured=TimeMeaning(meaning='unclear'))
        result=await self.coordinator.search('梳理2024年全国两会的主要议程时间线',now=NOW)
        self.assertEqual(result['status'],'no_evidence')
        self.assertEqual(result['time_kind'],'unconstrained')
        self.assertIsNone(self.retrieval.search.await_args.kwargs['criteria'])
        self.assertIn('2024年',self.retrieval.search.await_args.args[0])

    async def test_agent_query_cannot_drop_original_publication_scope(self):
        from services.rag.temporal import parse_time
        scope=parse_time('近期社会民生领域的新闻',now=NOW)
        outside=await self.coordinator.search('社会 民生',now=NOW,publication_scope=scope)
        self.assertEqual(outside['status'],'out_of_coverage')
        self.assertEqual(outside['time_source'],'default_recent_seven_days')
        self.retrieval.search.assert_not_awaited()
        self.coordinator.coverage.return_value=(datetime(2020,1,1,tzinfo=timezone.utc),
                                                datetime(2026,12,3,tzinfo=timezone.utc))
        result=await self.coordinator.search('社会 民生',now=NOW,publication_scope=scope)
        self.assertEqual(result['status'],'no_evidence')
        fields=self.retrieval.search.await_args.kwargs['criteria'].must
        self.assertEqual(fields[0].key,'publish_time')
        self.assertEqual(fields[0].range.gte,scope.start)
        self.assertEqual(fields[0].range.lt,scope.end)

    async def test_event_does_not_filter_publication(self):
        await self.coordinator.search('2023年发生的事件', now=NOW)
        self.assertIsNone(self.retrieval.search.await_args.kwargs['criteria'])

    async def test_outside_coverage_empty_and_failure_are_distinct(self):
        recent = await self.coordinator.search('最近科技领域有哪些重要新闻？', now=NOW)
        self.assertEqual(recent['status'], 'out_of_coverage')
        self.assertEqual(recent['time_source'], 'default_recent_seven_days')
        outside = await self.coordinator.search('今天发布的新闻', now=NOW)
        self.assertEqual(outside['status'], 'out_of_coverage')
        self.retrieval.search.assert_not_awaited()
        empty = await self.coordinator.search('2023年发布的新闻', now=NOW)
        self.assertEqual(empty['status'], 'no_evidence')
        self.assertEqual(empty['coverage_status'], 'within_bounds')
        partial = await self.coordinator.search('2025年发布的新闻', now=NOW)
        self.assertEqual(partial['coverage_status'], 'partially_outside_bounds')
        self.coordinator.coverage.return_value = (datetime(2020, 6, 1, tzinfo=timezone.utc),
                                                  datetime(2025, 12, 1, tzinfo=timezone.utc))
        partial = await self.coordinator.search('2020年发布的新闻', now=NOW)
        self.assertEqual(partial['coverage_status'], 'partially_outside_bounds')
        self.coordinator.coverage.return_value = (datetime(2024, 1, 1, tzinfo=ZoneInfo('Asia/Shanghai')).astimezone(timezone.utc),
                                                  datetime(2025, 12, 1, tzinfo=timezone.utc))
        self.assertEqual((await self.coordinator.search('2023年发布的新闻', now=NOW))['status'], 'out_of_coverage')
        self.coordinator.coverage.return_value = (None, None)
        unknown = await self.coordinator.search('2023年发布的新闻', now=NOW)
        self.assertEqual(unknown['coverage_status'], 'unknown')
        self.retrieval.search.side_effect = RuntimeError('qdrant unavailable')
        failure = await self.coordinator.search('2023年发布的新闻', now=NOW)
        self.assertEqual(failure['status'], 'service_error')

    async def test_intent_scope_and_invalid(self):
        self.assertEqual((await self.coordinator.search('你好', now=NOW))['status'], 'non_news')
        self.assertEqual((await self.coordinator.search('1+1?', now=NOW))['intent'], 'general')
        self.assertEqual((await self.coordinator.search('什么是人工智能？', now=NOW))['intent'], 'general')
        self.assertEqual((await self.coordinator.search('什么是新闻报道中的人工智能？', now=NOW))['intent'], 'news')
        self.assertEqual((await self.coordinator.search('什么是人工智能？', now=NOW, news_id=3))['intent'], 'current_news')
        self.assertEqual((await self.coordinator.search('这篇新闻的内容', now=NOW))['reason'], 'current_news_required')
        self.assertEqual((await self.coordinator.search('明天的新闻', now=NOW))['reason'], 'time_ambiguous')
        for kwargs in ({'news_id':0}, {'category_id':True}, {'top_k':6}, {'rewrite':1}):
            with self.assertRaises(ValueError):
                await self.coordinator.search('新闻', now=NOW, **kwargs)
