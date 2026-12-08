from datetime import datetime, timezone
from types import SimpleNamespace
from unittest import IsolatedAsyncioTestCase
from unittest.mock import AsyncMock
from zoneinfo import ZoneInfo
from services.rag.temporal import parse_time, interpret_time, TimeMeaning

SH = ZoneInfo('Asia/Shanghai')
NOW = datetime(2026, 12, 2, 15, tzinfo=SH)


class TemporalTests(IsolatedAsyncioTestCase):
    async def test_relative_calendar_and_boundaries(self):
        for query, start, end in [
            ('昨天的新闻', datetime(2026,12,1,tzinfo=SH), datetime(2026,12,2,tzinfo=SH)),
            ('最近七个自然日的报道', datetime(2026,11,26,tzinfo=SH), datetime(2026,12,3,tzinfo=SH)),
            ('2024年2月29日发布', datetime(2024,2,29,tzinfo=SH), datetime(2024,3,1,tzinfo=SH)),
            ('2023年发布', datetime(2023,1,1,tzinfo=SH), datetime(2024,1,1,tzinfo=SH)),
            ('2023年12月报道', datetime(2023,12,1,tzinfo=SH), datetime(2024,1,1,tzinfo=SH))]:
            with self.subTest(query=query):
                result = parse_time(query, now=NOW)
                self.assertEqual(result.kind, 'publication')
                self.assertEqual(result.start, start.astimezone(timezone.utc))
                self.assertEqual(result.end, end.astimezone(timezone.utc))
        self.assertEqual(parse_time('2023年发生的事件', now=NOW).kind, 'event')
        recent = await interpret_time('最近科技领域有哪些重要新闻？', now=NOW)
        self.assertEqual(recent.kind, 'publication')
        self.assertEqual(recent.source, 'default_recent_seven_days')
        self.assertEqual(recent.start, datetime(2026,11,26,tzinfo=SH).astimezone(timezone.utc))
        self.assertEqual(recent.end, datetime(2026,12,3,tzinfo=SH).astimezone(timezone.utc))
        rolling = parse_time('最近24小时发布', now=NOW)
        self.assertEqual(rolling.start, datetime(2026,12,1,7,tzinfo=timezone.utc))
        self.assertEqual(rolling.end, datetime(2026,12,2,7,tzinfo=timezone.utc))
        self.assertEqual(parse_time('普通新闻', now=NOW).kind, 'none')
        for query in ('2023年2月29日报道', '2023年到2024年报道', '上周新闻',
                      '昨天和今天', '2023年昨天新闻', '最近0小时', '2023年1月至3月报道',
                      '明天的新闻', '2023年到次年', '2023年前报道', '2023年以后发布',
                      '2023年2月上旬报道', '2023年2月份7日报道', '2023年第一季度报道',
                      '2月7日发布的新闻', '昨晚发布的新闻', '2024年2月7日上午发布',
                      '上星期发布的新闻', '前几天的报道', '前年报道'):
            self.assertEqual(parse_time(query, now=NOW).kind, 'clarify')
        with self.assertRaises(ValueError):
            parse_time('昨天', now=NOW.replace(tzinfo=None))
        self.assertEqual((await interpret_time('2023年地震', now=NOW)).kind, 'unconstrained')

    async def test_llm_semantic_classification_cannot_change_dates(self):
        manager=SimpleNamespace(structured=AsyncMock(return_value=SimpleNamespace(
            structured=TimeMeaning(meaning='event'))))
        result=await interpret_time('2023年的事情', now=NOW, manager=manager)
        self.assertEqual(result.kind, 'event')
        self.assertEqual(result.start, datetime(2022,12,31,16,tzinfo=timezone.utc))
        manager.structured.side_effect=RuntimeError()
        self.assertEqual((await interpret_time('2023年的事情',now=NOW,manager=manager)).kind,'unconstrained')
        manager.structured.side_effect=None
        manager.structured.return_value=SimpleNamespace(structured=TimeMeaning(meaning='unclear'))
        result=await interpret_time('梳理2024年全国两会的主要议程时间线',now=NOW,manager=manager)
        self.assertEqual(result.kind,'unconstrained')
        self.assertEqual(result.start,datetime(2023,12,31,16,tzinfo=timezone.utc))
