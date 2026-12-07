"""多轮上下文与工具选择回归（确定性测试，不调用真实模型）。"""
import unittest
from types import SimpleNamespace

from services.agent.routing import Router
from services.agent.tools import NewsDetailTool, SearchNewsTool, NewsStatsTool, format_stats_result
from tests.test_agent_graph import FakeIndexer, FakeManager, _point


class RouterMultiTurnTests(unittest.TestCase):
    def test_summary_question_routes_to_content_agent(self):
        decision = Router(None).rule('帮我汇总一下所有同类型的新闻')
        self.assertEqual(decision.route, 'agent')
        self.assertEqual(decision.reason, 'content_summary_requires_retrieval')

    def test_summary_with_explicit_count_routes_stats(self):
        decision = Router(None).rule('统计一下同类型新闻的数量')
        self.assertEqual(decision.route, 'stats')

    def test_similar_news_routes_agent(self):
        decision = Router(None).rule('查找类似的报道')
        self.assertEqual(decision.route, 'agent')

    def test_plain_fact_stays_rag(self):
        self.assertEqual(Router(None).rule('通信技术试验卫星十一号的发射时间是什么？').route, 'rag')


class ToolDescriptionTests(unittest.TestCase):
    def test_content_tools_do_not_instruct_stats_for_summary(self):
        self.assertIn('同类型', SearchNewsTool.description)
        self.assertIn('新闻内容/同类新闻汇总不要使用', NewsStatsTool.description)
        self.assertIn('原文', NewsDetailTool.description)


class StatsFormatTests(unittest.TestCase):
    def test_category_stats_are_natural_language(self):
        text=format_stats_result('category_count', {'categories':[{'name':'头条','count':50},{'name':'社会','count':51}]})
        self.assertIn('头条 50 条',text)
        self.assertIn('社会 51 条',text)
        self.assertNotIn('{',text)
        self.assertNotIn('None',text)

    def test_count_stats_do_not_expose_raw_dict(self):
        text=format_stats_result('news_count', {'count':403})
        self.assertIn('403 条新闻',text)
        self.assertNotIn('count',text)

class DetailEvidenceTests(unittest.IsolatedAsyncioTestCase):
    async def test_detail_reads_return_citable_evidence(self):
        from tests.test_agent_graph import FakeSource
        tool = NewsDetailTool(FakeSource(), indexer=FakeIndexer())
        result = await tool(SimpleNamespace(news_id=1), SimpleNamespace(
            user_id=1, news_id=None, category_id=None))
        self.assertEqual(result.status, 'ok')
        self.assertTrue(result.evidence)
        self.assertEqual(result.evidence[0]['id'], 'p1')


class AgentContextTests(unittest.IsolatedAsyncioTestCase):
    async def test_agent_messages_include_prior_turns(self):
        from services.agent.graph import AgentRunner
        from services.agent.tools import ToolRegistry, SearchNewsArgs
        from services.agent.tools import ToolResult

        class Tool:
            name = 'search_news'; description = 'x'; args_model = SearchNewsArgs
            async def __call__(self, args, ctx, *, budget=None, now=None):
                return ToolResult(status='ok', summary='ok', evidence=[])

        class CaptureManager(FakeManager):
            def __init__(self):
                super().__init__([[]])
                self.seen = None
            async def tool_call(self, messages, tools, model_id=None):
                self.seen = messages
                return await super().tool_call(messages, tools, model_id)

        registry = ToolRegistry(); registry.register(Tool())
        manager = CaptureManager()
        memory = SimpleNamespace(summary=None, messages=(
            {'role': 'user', 'content': '上一轮问题'},
            {'role': 'assistant', 'content': '上一轮回答'},
        ))
        runner = AgentRunner(manager=manager, registry=registry, indexer=FakeIndexer(),
                             model_id='agnes-flash', memory=memory)
        await runner.run(question='这一轮问题', user_id=1)
        contents = [m['content'] for m in manager.seen]
        self.assertIn('上一轮问题', contents)
        self.assertIn('上一轮回答', contents)
