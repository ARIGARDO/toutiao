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

    async def test_model_decides_complete_request_before_heuristic(self):
        class Manager:
            async def structured(self, messages, schema, model_id=None):
                self.messages = messages
                return SimpleNamespace(structured=schema(route='agent', reason='多个目标'))
        manager = Manager()
        result = await Router(manager).decide('按月统计并介绍新闻', context='此前的对话')
        self.assertEqual(result.route, 'agent')
        self.assertIn('此前的对话', manager.messages[-1]['content'])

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
    """验证 _answer_rag 在 R-01 判定升级时走 Agent、否则提交 RAG 回答。"""

    def _service(self):
        from unittest.mock import AsyncMock
        from services.agent.service import AgentService
        service = AgentService.__new__(AgentService)
        service.model_id = 'agnes-flash'
        service.manager = type('M', (), {'settings': type('S', (), {'select': lambda self, mid: type(
            'C', (), {'id': 'agnes-flash'})()})()})()
        service.store = type('Store', (), {'begin_turn': AsyncMock(return_value={
            'message_id': 'm', 'revision': 1, 'model_id': 'agnes-flash'}),
            'commit_answer': AsyncMock(return_value={'message_id': 'm', 'answer_version_id': 'v'})})()
        service.memory = type('Mem', (), {'prepare': AsyncMock(return_value=None)})()
        service.search = type('Search', (), {
            'retrieval': type('R', (), {'validator': object()})(),
            'search': __import__('unittest.mock', fromlist=['AsyncMock']).AsyncMock(
                return_value={'status': 'ok', 'evidence': [{'id': 'p1'}], 'time_kind': None})})()
        service.store.record_resolution = __import__('unittest.mock', fromlist=['AsyncMock']).AsyncMock()
        return service

    async def test_upgrade_branch_calls_agent(self):
        from unittest.mock import AsyncMock, patch
        from services.agent.service import AgentTaskRequest
        from services.agent.budget import TaskBudget
        from services.agent.routing import RouteDecision
        from datetime import datetime, timezone
        service = self._service()
        service._answer_agent = AsyncMock(return_value={'status': 'complete', 'route': 'agent'})
        with patch('services.agent.service.ContextBuilder') as builder, \
             patch('services.agent.service.EvidenceRegistry') as registry, \
             patch('services.agent.service.GenerationService') as generation, \
             patch('services.agent.service.resolve_reference', return_value={'status': 'not_needed', 'reference': None}), \
             patch('services.agent.service.should_upgrade_after_rag', return_value=(True, 'gap')):
            builder.return_value.build = AsyncMock(return_value=['span'])
            registry.register = AsyncMock(return_value=type('E', (), {'items': ['e']})())
            generation.return_value.answer = AsyncMock(return_value={
                'status': 'insufficient', 'answer': '', 'citations': []})
            result = await service._answer_rag(
                type('U', (), {'id': 1})(), 'conv',
                AgentTaskRequest(question='对比两篇报道'), RouteDecision('rag', 'rule', 'r'),
                request_id=None, now=datetime.now(timezone.utc), budget=TaskBudget())
        self.assertEqual(result['route'], 'agent')
        service._answer_agent.assert_awaited_once()

    async def test_no_upgrade_commits_rag(self):
        from unittest.mock import AsyncMock, patch
        from services.agent.service import AgentTaskRequest
        from services.agent.budget import TaskBudget
        from services.agent.routing import RouteDecision
        from datetime import datetime, timezone
        service = self._service()
        service._answer_agent = AsyncMock()
        with patch('services.agent.service.ContextBuilder') as builder, \
             patch('services.agent.service.EvidenceRegistry') as registry, \
             patch('services.agent.service.GenerationService') as generation, \
             patch('services.agent.service.resolve_reference', return_value={'status': 'not_needed', 'reference': None}), \
             patch('services.agent.service.should_upgrade_after_rag', return_value=(False, 'sufficient')):
            builder.return_value.build = AsyncMock(return_value=['span'])
            registry.register = AsyncMock(return_value=type('E', (), {'items': ['e']})())
            generation.return_value.answer = AsyncMock(return_value={
                'status': 'complete', 'answer': '回答 [E1]', 'citations': []})
            result = await service._answer_rag(
                type('U', (), {'id': 1})(), 'conv',
                AgentTaskRequest(question='简单问题'), RouteDecision('rag', 'rule', 'r'),
                request_id=None, now=datetime.now(timezone.utc), budget=TaskBudget())
        self.assertEqual(result['route'], 'rag')
        service._answer_agent.assert_not_called()
        service.store.commit_answer.assert_awaited_once()
