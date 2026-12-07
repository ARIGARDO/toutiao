"""C41 调整后合约：应用级预算、保守估算、输出上限与超预算拒绝。"""
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock

from services.rag.budget import Budget, ConservativeCounter, allocate_budget
from services.rag.evidence import Evidence, EvidenceRegistry
from services.rag.generation import AnswerDraft, GenerationService, answer_model_settings
from evaluation.budget_guard import CallBudget, guarded_manager
from tests.test_llm_conf import settings


def registry():
    return EvidenceRegistry([Evidence('E1', 1, '自编标题', None, '正文', 0, 2, ((0, 1), (1, 2)),
                                     'a' * 64, ('point',), '/news/detail/1')])


class C41ContractTests(unittest.IsolatedAsyncioTestCase):
    def test_counter_is_byte_envelope_not_exact(self):
        counter = ConservativeCounter()
        estimate = counter.text('中文')
        self.assertEqual(estimate, 6)
        messages = counter.messages([{'role': 'user', 'content': '中文'}])
        self.assertEqual(messages.method, 'utf8_bytes_plus_envelope')
        self.assertFalse(messages.exact)

    def test_allocate_budget_reserves_output_and_safety(self):
        plan = allocate_budget('系统提示', '问题', output_tokens=2048, safety_tokens=512)
        self.assertIsInstance(plan, Budget)
        self.assertEqual(plan.output_tokens, 2048)
        self.assertEqual(plan.safety_tokens, 512)
        self.assertFalse(plan.exact)

    def test_allocate_budget_rejects_overflow(self):
        with self.assertRaises(ValueError):
            allocate_budget('提示', '问' * 40000, output_tokens=2048, safety_tokens=512)

    def test_output_settings_bound_provider_max(self):
        with self.assertRaises(ValueError):
            answer_model_settings(settings(), model_id='test', output_tokens=4096,
                                  declared_provider_max_output=2048)

    async def test_generation_rejects_over_budget(self):
        spec = SimpleNamespace(capabilities=SimpleNamespace(context_window=800), max_output_tokens=256)
        model = SimpleNamespace(settings=SimpleNamespace(select=lambda _: spec),
                                structured=AsyncMock())
        with self.assertRaises(ValueError):
            await GenerationService(model).answer('问' * 600, registry())

    def test_guarded_manager_rejects_reserve_below_output(self):
        spec = settings().select('test')
        with tempfile.TemporaryDirectory() as temp:
            budget = CallBudget(Path(temp) / 'journal', max_calls=1, max_cost='1', input_price='1',
                                output_price='1', input_reserve=8192, output_reserve=32, model_id='test')
            try:
                with self.assertRaises(ValueError):
                    guarded_manager(settings(), budget)
            finally:
                budget.close()
