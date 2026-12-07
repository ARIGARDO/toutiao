"""S06 能力路由与 R-01 受控升级测试。"""
import unittest
from types import SimpleNamespace

from services.agent.routing import Router, should_upgrade_after_rag


class RouterRuleTests(unittest.IsolatedAsyncioTestCase):
    async def test_stats_rule(self):
        decision = await Router().decide('知识库里一共有多少条新闻？')
        self.assertEqual(decision.route, 'stats')
        self.assertEqual(decision.source, 'rule')

    async def test_agent_rule_by_capability(self):
        decision = await Router().decide('对比这两篇报道并分别说明各自的发布时间')
        self.assertEqual(decision.route, 'agent')

    async def test_rag_rule(self):
        decision = await Router().decide('通信技术试验卫星十一号由哪种火箭发射？')
        self.assertEqual(decision.route, 'rag')

    async def test_manual_mode_is_rag_only(self):
        decision = await Router().decide('随便问点什么', mode='manual')
        self.assertEqual(decision.route, 'rag')
        self.assertEqual(decision.reason, 'manual_mode_rag_only')

    async def test_llm_fallback(self):
        class FakeManager:
            async def structured(self, messages, schema, model_id=None):
                return SimpleNamespace(structured=schema(route='agent', reason='需要多工具'),
                                       usage={'input_tokens': 5, 'output_tokens': 2, 'total_tokens': 7},
                                       usage_source='actual')

        decision = await Router(FakeManager(), model_id='agnes-flash').decide('帮我看看这个')
        self.assertEqual(decision.route, 'agent')
        self.assertEqual(decision.source, 'llm')

    async def test_llm_failure_falls_back_to_rag(self):
        class BrokenManager:
            async def structured(self, *args, **kwargs):
                raise RuntimeError('fail')

        decision = await Router(BrokenManager()).decide('帮我看看这个')
        self.assertEqual(decision.route, 'rag')
        self.assertEqual(decision.source, 'fallback')


class UpgradeTests(unittest.TestCase):
    def test_auto_insufficient_with_direction_upgrades(self):
        upgrade, reason = should_upgrade_after_rag(
            mode='auto', rag_result={'status': 'insufficient', 'evidence': [{'id': 'p1'}]},
            question='对比两篇报道的差异', has_budget=True)
        self.assertTrue(upgrade)
        self.assertIn('direction', reason)

    def test_manual_never_upgrades(self):
        upgrade, reason = should_upgrade_after_rag(
            mode='manual', rag_result={'status': 'insufficient', 'evidence': []},
            question='对比两篇报道')
        self.assertFalse(upgrade)

    def test_no_upgrade_on_service_failure_or_coverage(self):
        for status in ('service_error', 'out_of_coverage', 'permission_denied', 'clarification_required',
                       'insufficient_budget', 'non_news'):
            upgrade, _ = should_upgrade_after_rag(
                mode='auto', rag_result={'status': status}, question='对比两篇报道', has_budget=True)
            self.assertFalse(upgrade, status)

    def test_no_upgrade_when_answer_complete(self):
        upgrade, _ = should_upgrade_after_rag(
            mode='auto', rag_result={'status': 'complete'}, question='对比', has_budget=True)
        self.assertFalse(upgrade)

    def test_no_upgrade_when_budget_exhausted_or_already_used(self):
        upgrade, _ = should_upgrade_after_rag(
            mode='auto', rag_result={'status': 'insufficient', 'evidence': [{'id': 'p'}]},
            question='对比', has_budget=False)
        self.assertFalse(upgrade)
        upgrade, _ = should_upgrade_after_rag(
            mode='auto', rag_result={'status': 'insufficient', 'evidence': [{'id': 'p'}]},
            question='对比', upgrade_used=True, has_budget=True)
        self.assertFalse(upgrade)

    def test_no_upgrade_without_feasible_direction(self):
        upgrade, reason = should_upgrade_after_rag(
            mode='auto', rag_result={'status': 'no_evidence', 'evidence': []},
            question='今天天气怎么样', has_budget=True)
        self.assertFalse(upgrade)


class ServiceUpgradeBranchTests(unittest.IsolatedAsyncioTestCase):
    """验证 AgentService 在 R-01 判定升级时走 Agent 而不是继续 RAG。"""

    async def test_upgrade_branch_calls_agent(self):
        from unittest.mock import AsyncMock, patch
        from services.agent.service import AgentService

        service = AgentService.__new__(AgentService)
        service.model_id = 'agnes-flash'
        from services.agent.routing import RouteDecision
        service.router = type('R', (), {'decide': AsyncMock(return_value=RouteDecision('rag', 'rule', 'r'))})()
        service.search = type('S', (), {'search': AsyncMock(return_value={
            'status': 'insufficient', 'evidence': [{'id': 'p1'}]})})()
        service.answer_service = type('A', (), {'answer': AsyncMock(return_value={'status': 'complete'})})()
        service._authenticate = AsyncMock(return_value=type('U', (), {'id': 1})())
        service._answer_agent = AsyncMock(return_value={'status': 'complete', 'route': 'agent'})
        with patch('services.agent.service.should_upgrade_after_rag', return_value=(True, 'gap')):
            result = await service.answer('token', 'conv', {'question': '对比两篇报道', 'mode': 'auto'})
        self.assertEqual(result['route'], 'agent')
        service._answer_agent.assert_awaited_once()
        service.answer_service.answer.assert_not_called()

    async def test_no_upgrade_keeps_rag(self):
        from unittest.mock import AsyncMock, patch
        from services.agent.service import AgentService

        service = AgentService.__new__(AgentService)
        service.model_id = 'agnes-flash'
        from services.agent.routing import RouteDecision
        service.router = type('R', (), {'decide': AsyncMock(return_value=RouteDecision('rag', 'rule', 'r'))})()
        service.search = type('S', (), {'search': AsyncMock(return_value={
            'status': 'complete', 'evidence': []})})()
        service.answer_service = type('A', (), {'answer': AsyncMock(return_value={
            'status': 'complete', 'route': 'rag'})})()
        service._authenticate = AsyncMock(return_value=type('U', (), {'id': 1})())
        service._answer_agent = AsyncMock()
        with patch('services.agent.service.should_upgrade_after_rag', return_value=(False, 'sufficient')):
            result = await service.answer('token', 'conv', {'question': '简单问题', 'mode': 'auto'})
        self.assertEqual(result['route'], 'rag')
        service._answer_agent.assert_not_called()
