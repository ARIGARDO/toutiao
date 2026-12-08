from datetime import datetime, timezone
from unittest import TestCase
from zoneinfo import ZoneInfo
from services.rag.followup import candidates, restore
from services.rag.temporal import parse_time

class FollowupTests(TestCase):
    def test_ambiguous_month_and_persisted_clarification(self):
        history = [{'role':'assistant','content':'按月发布数量：2023-08 216 条、2025-08 51 条、2025-10 5 条'}]
        question = '8月发布了什么新闻，简单介绍一下'
        self.assertEqual(candidates(question, history), ['2023年8月','2025年8月'])
        history += [{'role':'user','content':question}, {'role':'assistant','content':'请确认具体月份：2023年8月、2025年8月？'}]
        self.assertEqual(restore('23年8月', history), '2023年8月发布了什么新闻，简单介绍一下')
        self.assertEqual(restore('2023年', history), '2023年8月发布了什么新闻，简单介绍一下')
        self.assertEqual(restore('2023-08', history), '2023年8月发布了什么新闻，简单介绍一下')
        self.assertEqual(restore('介绍其他科技新闻', history), '介绍其他科技新闻')
        self.assertEqual(restore('2023年9月', history), '2023年9月')
        self.assertEqual(restore('2023年8月', []), '2023年8月')
        ambiguous = history[:-1] + [{'role':'assistant','content':'请确认具体月份：1923年8月、2023年8月？'}]
        self.assertEqual(restore('23年8月', ambiguous), '23年8月')
        changed = history + [{'role':'user','content':'换个话题'}, {'role':'assistant','content':'请问新话题是什么？'}]
        self.assertEqual(restore('23年8月', changed), '23年8月')

    def test_calendar_months(self):
        now = datetime(2026, 12, 8, tzinfo=ZoneInfo('Asia/Shanghai'))
        for value in ['2023年8月','2023-08','2023年8月份']:
            parsed = parse_time(value, now=now)
            self.assertEqual(parsed.kind, 'publication')
            self.assertEqual(parsed.start, datetime(2023,7,31,16,tzinfo=timezone.utc))
            self.assertEqual(parsed.end, datetime(2023,8,31,16,tzinfo=timezone.utc))
        self.assertEqual(parse_time('去年8月', now=now).start, datetime(2025,7,31,16,tzinfo=timezone.utc))
        self.assertEqual(parse_time('上个月', now=now).start, datetime(2026,10,31,16,tzinfo=timezone.utc))
        self.assertEqual(parse_time('8月份', now=now).kind, 'clarify')
