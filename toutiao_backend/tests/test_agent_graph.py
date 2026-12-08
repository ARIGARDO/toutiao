"""S06 LangGraph 单 Agent：决策循环、预算、重复调用与终止（全部离线假模型）。"""
import unittest
from types import SimpleNamespace

from services.agent.budget import TaskBudget
from services.agent.graph import AgentRunner, AgentUnsupportedModel
from services.agent.tools import SearchNewsArgs, NewsStatsArgs, ToolRegistry, ToolResult
from services.llm import Generation

TEXT = '正文247米'


def _doc():
    return SimpleNamespace(news_id=1, title='测试新闻', clean=SimpleNamespace(
        text=TEXT, spans=tuple((i, i + 1) for i in range(len(TEXT)))),
        revision='a' * 64, publish_time=None, category_id=1, author=None)


def _point():
    return SimpleNamespace(id='p1', payload={
        'news_id': 1, 'title': '测试新闻', 'text': TEXT, 'body': TEXT,
        'clean_start': 0, 'clean_end': len(TEXT), 'source_revision': 'a' * 64,
        'index_version': 'v1', 'source_spans': [[i, i + 1] for i in range(len(TEXT))],
        'publish_time': None, 'chunk_index': 0})


class FakeStore:
    collection = 'c'

    def __init__(self):
        self.client = self
        self.points = [_point()]

    def scroll(self, collection, scroll_filter=None, offset=None, limit=128, with_payload=True,
               with_vectors=False):
        return list(self.points), None

    def check_active(self):
        return None


class FakeSource:
    async def read_many(self, ids):
        return {1: _doc()} if 1 in ids else {}

    async def read(self, news_id):
        return _doc() if news_id == 1 else None


class FakeIndexer:
    def __init__(self):
        self.store = FakeStore()
        self.source = FakeSource()

    async def valid_points(self, points):
        return list(points)


class FakeSearchTool:
    name = 'search_news'
    description = '检索'
    args_model = SearchNewsArgs

    def __init__(self):
        self.calls = []

    async def __call__(self, args, ctx, *, budget=None, now=None):
        self.calls.append((args.query, ctx.user_id))
        return ToolResult(status='ok', summary='检索到 1 条证据',
                          evidence=[{'id': 'p1', 'news_id': 1, 'title': '测试新闻',
                                     'text': TEXT, 'clean_start': 0, 'clean_end': len(TEXT),
                                     'source_revision': 'a' * 64, 'index_version': 'v1',
                                     'source_spans': [[i, i + 1] for i in range(len(TEXT))]}])


def _capabilities(tools=True):
    return SimpleNamespace(tools=tools, structured_output=True, context_window=8192)


class FakeManager:
    def __init__(self, decisions, *, answer='最大坝高247米 [E1]', tools=True):
        self.decisions = list(decisions)
        self.answer = answer
        self.calls = 0
        self.settings = SimpleNamespace(select=lambda mid: SimpleNamespace(
            id='agnes-flash', capabilities=_capabilities(tools), max_output_tokens=2048))

    async def tool_call(self, messages, tools, model_id=None):
        self.calls += 1
        calls = self.decisions.pop(0) if self.decisions else []
        return Generation('agnes-flash', 'r', '', {'input_tokens': 10, 'output_tokens': 5,
                                                   'total_tokens': 15}, 'actual', None, tuple(calls))

    async def structured(self, messages, schema, model_id=None):
        return Generation('agnes-flash', 'r', 'ok', {'input_tokens': 10, 'output_tokens': 5,
                                                     'total_tokens': 15}, 'actual',
                          __import__('services.rag.generation', fromlist=['AnswerDraft']).AnswerDraft(
                              status='complete', answer=self.answer), ())


def _runner(decisions, *, budget=None, tools=True):
    registry = ToolRegistry()
    registry.register(FakeSearchTool())
    return AgentRunner(manager=FakeManager(decisions, tools=tools), registry=registry,
                       indexer=FakeIndexer(), model_id='agnes-flash',
                       budget=budget or TaskBudget())


class AgentGraphTests(unittest.IsolatedAsyncioTestCase):
    async def test_tool_then_answer(self):
        runner = _runner([[{'name': 'search_news', 'args': {'query': '坝高'}}], []])
        outcome = await runner.run(question='最大坝高是多少？', user_id=1)
        self.assertEqual(outcome.status, 'complete')
        self.assertIn('247', outcome.answer)
        self.assertEqual(outcome.citations[0].label, 'E1')
        self.assertEqual(len(outcome.tool_trace), 1)
        self.assertEqual(outcome.tool_trace[0]['status'], 'ok')

    async def test_statistics_survive_alongside_news_evidence(self):
        class Stats:
            name = 'news_stats'
            description = '统计'
            args_model = NewsStatsArgs
            async def __call__(self, args, ctx, *, budget=None, now=None):
                return ToolResult(status='ok', data={'metric':'news_count', 'result':{'count':42}})
        registry = ToolRegistry()
        registry.register(FakeSearchTool())
        registry.register(Stats())
        decisions = [[{'name':'news_stats','args':{'metric':'news_count'}},
                      {'name':'search_news','args':{'query':'坝高'}}], []]
        outcome = await AgentRunner(manager=FakeManager(decisions), registry=registry,
                                    indexer=FakeIndexer(), model_id='agnes-flash').run(question='统计并介绍', user_id=1)
        self.assertEqual(outcome.status, 'complete')
        self.assertIn('42 条新闻', outcome.answer)
        self.assertIn('247', outcome.answer)
        self.assertEqual([item['tool'] for item in outcome.tool_trace], ['news_stats', 'search_news'])

    async def test_statistics_are_delivered_when_other_work_cannot_finish(self):
        class Stats:
            name = 'news_stats'
            description = '统计'
            args_model = NewsStatsArgs
            async def __call__(self, args, ctx, *, budget=None, now=None):
                return ToolResult(status='ok', data={'metric':'news_count','result':{'count':42}})
        registry=ToolRegistry(); registry.register(Stats())
        manager=FakeManager([[{'name':'news_stats','args':{'metric':'news_count'}}], []])
        outcome=await AgentRunner(manager=manager, registry=registry, indexer=FakeIndexer(),
                                  model_id='agnes-flash').run(question='统计并介绍',user_id=1)
        self.assertEqual(outcome.status,'partial')
        self.assertIn('42 条新闻',outcome.answer)
        self.assertIn('其他部分暂未完成',outcome.answer)

    async def test_partial_statistics_include_available_time_choices(self):
        class Stats:
            name='news_stats'; description='统计'; args_model=NewsStatsArgs
            async def __call__(self, args, ctx, *, budget=None, now=None):
                return ToolResult(status='ok', data={'metric':'publish_by_month', 'result':{'months':[
                    {'month':'2023-08','count':216},{'month':'2025-08','count':51}]}})
        class Ambiguous:
            name='search_news'; description='检索'; args_model=SearchNewsArgs
            async def __call__(self, args, ctx, *, budget=None, now=None):
                return ToolResult(status='error', error_code='time_ambiguous', summary='需要澄清')
        registry=ToolRegistry(); registry.register(Stats()); registry.register(Ambiguous())
        manager=FakeManager([[{'name':'news_stats','args':{'metric':'publish_by_month'}},
                              {'name':'search_news','args':{'query':'8月新闻'}}], []])
        result=await AgentRunner(manager=manager, registry=registry, indexer=FakeIndexer(), model_id='agnes-flash').run(
            question='统计并介绍8月新闻',user_id=1, task_plan={'clarification':'请确认具体月份：2023年8月、2025年8月？'})
        self.assertEqual(result.status,'partial')
        self.assertIn('216 条',result.answer)
        self.assertIn('2023年8月、2025年8月',result.answer)

    async def test_out_of_coverage_reports_latest_date_not_generic_insufficient(self):
        class OldNews:
            name='search_news';description='检索';args_model=SearchNewsArgs
            async def __call__(self,args,ctx,*,budget=None,now=None):
                return ToolResult(status='out_of_coverage',error_code='out_of_coverage',summary='范围外',
                    data={'coverage':{'end':'2025-09-22T02:30:00+00:00'},'time_source':'default_recent_seven_days'})
        registry=ToolRegistry();registry.register(OldNews())
        manager=FakeManager([[{'name':'search_news','args':{'query':'社会 民生'}}],[]])
        result=await AgentRunner(manager=manager,registry=registry,indexer=FakeIndexer(),model_id='agnes-flash').run(
            question='汇总近期社会民生领域新闻',user_id=1)
        self.assertEqual(result.status,'out_of_coverage')
        self.assertIn('2025年09月22日',result.answer)
        self.assertIn('近7个自然日',result.answer)
        self.assertEqual(result.citations,[])

    async def test_duplicate_tool_call_is_not_reexecuted(self):
        calls = [[{'name': 'search_news', 'args': {'query': '坝高'}}],
                 [{'name': 'search_news', 'args': {'query': '坝高'}}], []]
        runner = _runner(calls)
        outcome = await runner.run(question='最大坝高是多少？', user_id=1)
        statuses = [t['status'] for t in outcome.tool_trace]
        self.assertIn('duplicate', statuses)
        self.assertEqual(outcome.status, 'complete')

    async def test_decision_limit_terminates(self):
        budget = TaskBudget(max_decisions=2)
        calls = [[{'name': 'search_news', 'args': {'query': 'a'}}],
                 [{'name': 'search_news', 'args': {'query': 'b'}}],
                 [{'name': 'search_news', 'args': {'query': 'c'}}]]
        runner = _runner(calls, budget=budget)
        outcome = await runner.run(question='问题', user_id=1)
        self.assertEqual(outcome.status, 'partial')
        self.assertLessEqual(outcome.budget['decisions'], 2)

    async def test_unsupported_model_rejected(self):
        with self.assertRaises(AgentUnsupportedModel):
            _runner([[]], tools=False)

    async def test_unknown_tool_rejected(self):
        runner = _runner([[{'name': 'drop_table', 'args': {}}], []])
        outcome = await runner.run(question='问题', user_id=1)
        self.assertEqual(outcome.tool_trace[0]['status'], 'rejected')
        self.assertEqual(outcome.status, 'insufficient')

    async def test_no_evidence_returns_insufficient(self):
        runner = _runner([[]])
        outcome = await runner.run(question='问题', user_id=1)
        self.assertEqual(outcome.status, 'insufficient')

    async def test_budget_records_tokens(self):
        budget = TaskBudget()
        runner = _runner([[{'name': 'search_news', 'args': {'query': '坝高'}}], []], budget=budget)
        await runner.run(question='最大坝高是多少？', user_id=1)
        self.assertGreater(budget.input_tokens, 0)
        self.assertGreaterEqual(budget.tool_calls, 1)


class AgentCancellationTests(unittest.IsolatedAsyncioTestCase):
    async def test_cancel_stops_further_tool_calls(self):
        import asyncio
        from services.agent.tools import ToolResult

        class SlowTool:
            name = 'search_news'
            description = '慢检索'
            args_model = SearchNewsArgs

            def __init__(self):
                self.calls = 0

            async def __call__(self, args, ctx, *, budget=None, now=None):
                self.calls += 1
                await asyncio.sleep(5)
                return ToolResult(status='ok', summary='ok', evidence=[])

        tool = SlowTool()
        registry = ToolRegistry(); registry.register(tool)
        manager = FakeManager([[{'name': 'search_news', 'args': {'query': 'q'}}]])
        runner = AgentRunner(manager=manager, registry=registry, indexer=FakeIndexer(), model_id='agnes-flash')
        task = asyncio.create_task(runner.run(question='问题', user_id=1))
        await asyncio.sleep(0.1)
        task.cancel()
        with self.assertRaises(asyncio.CancelledError):
            await task
        self.assertEqual(tool.calls, 1)
        self.assertEqual(manager.calls, 1)

    async def test_repeated_tool_errors_terminate(self):
        class BrokenTool:
            name = 'search_news'
            description = '失败检索'
            args_model = SearchNewsArgs

            async def __call__(self, args, ctx, *, budget=None, now=None):
                raise RuntimeError('boom')

        registry = ToolRegistry(); registry.register(BrokenTool())
        manager = FakeManager([[{'name': 'search_news', 'args': {'query': 'a'}}],
                               [{'name': 'search_news', 'args': {'query': 'b'}}],
                               [{'name': 'search_news', 'args': {'query': 'c'}}]])
        runner = AgentRunner(manager=manager, registry=registry, indexer=FakeIndexer(), model_id='agnes-flash')
        outcome = await runner.run(question='问题', user_id=1)
        self.assertEqual(outcome.status, 'error')
        self.assertLessEqual(len(outcome.tool_trace), 3)


class TaskBudgetTests(unittest.TestCase):
    def test_limits(self):
        budget = TaskBudget(max_tool_calls=1, max_searches=1)
        budget.record_tool_call('search_news')
        with self.assertRaises(Exception):
            budget.record_tool_call('search_news')

    def test_invalid(self):
        with self.assertRaises(ValueError):
            TaskBudget(max_decisions=0)


class AgentStateBoundsTests(unittest.TestCase):
    def test_messages_and_evidence_are_bounded(self):
        from services.agent.state import MAX_EVIDENCE, bounded_messages, merge_evidence
        messages = [{'role': 'system', 'content': 's'}] + [
            {'role': 'user', 'content': str(i)} for i in range(20)]
        limited = bounded_messages(messages)
        self.assertLessEqual(len(limited), 12)
        self.assertEqual(limited[0]['role'], 'system')
        evidence = merge_evidence([], [{'id': str(i)} for i in range(20)])
        self.assertEqual(len(evidence), MAX_EVIDENCE)
