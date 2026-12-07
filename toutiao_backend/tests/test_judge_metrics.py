"""C71 自定义多指标 Judge：契约与受控调用测试。"""
import os
import tempfile
import unittest
from contextlib import asynccontextmanager
from pathlib import Path

from langchain_core.messages import AIMessage
from pydantic import ValidationError

from evaluation.budget_guard import CallBudget, guarded_manager
from evaluation.judge_metrics import JudgeScores, MeteredMultiMetricJudge
from services.chat.limits import ChatLimiter
from tests.test_llm_conf import settings


class JudgeScoresContract(unittest.TestCase):
    def test_int_values_are_coerced(self):
        value = JudgeScores(correctness=1, relevancy=0.5, completeness=0, citation_support=1, reason='ok')
        self.assertEqual(value.correctness, 1.0)
        self.assertEqual(value.completeness, 0.0)

    def test_out_of_range_rejected(self):
        with self.assertRaises(ValidationError):
            JudgeScores(correctness=1.2, relevancy=0.5, completeness=0.5, citation_support=0.5, reason='ok')
        with self.assertRaises(ValidationError):
            JudgeScores(correctness=-0.1, relevancy=0.5, completeness=0.5, citation_support=0.5, reason='ok')

    def test_extra_fields_rejected(self):
        with self.assertRaises(ValidationError):
            JudgeScores(correctness=0.5, relevancy=0.5, completeness=0.5, citation_support=0.5,
                        reason='ok', faithfulness=1.0)

    def test_empty_reason_rejected(self):
        with self.assertRaises(ValidationError):
            JudgeScores(correctness=0.5, relevancy=0.5, completeness=0.5, citation_support=0.5, reason='')


class JudgeGuard(unittest.IsolatedAsyncioTestCase):
    def test_metered_manager_required(self):
        with self.assertRaises(ValueError):
            MeteredMultiMetricJudge(object())

    async def test_gates_required(self):
        class Dummy:
            pass
        with self.assertRaises(ValueError):
            MeteredMultiMetricJudge(Dummy())
        from evaluation.budget_guard import MeteredManager
        manager = object.__new__(MeteredManager)
        judge = MeteredMultiMetricJudge(manager)
        with self.assertRaises(PermissionError):
            await judge.score(question='q', response='r', reference_answer='a', contexts=['c'],
                              c65_confirmed=False, human_review_confirmed=True, cost_authorized=True,
                              limiter=None, admission=None)


@unittest.skipUnless(os.getenv('S05_REDIS_TESTS') == '1', 'isolated Redis required')
class JudgeWithRedis(unittest.IsolatedAsyncioTestCase):
    async def test_single_call_records_budget(self):
        import redis.asyncio as redis
        from uuid import uuid4
        client = redis.Redis(host='127.0.0.1', port=6379, decode_responses=True)
        limiter = ChatLimiter(client, namespace='judgemetrics:' + uuid4().hex)
        admission = await limiter.acquire(1, 'judge-metric-key-01')

        class Fake:
            def with_structured_output(self, schema, **kwargs):
                self.schema = schema
                return self

            async def ainvoke(self, prompt):
                parsed = JudgeScores(correctness=0.9, relevancy=0.8, completeness=0.7,
                                     citation_support=1, reason='测试')
                return {'parsed': parsed, 'raw': AIMessage(content='ok', usage_metadata={
                    'input_tokens': 30, 'output_tokens': 20, 'total_tokens': 50})}

        @asynccontextmanager
        async def factory(spec, policy):
            yield Fake()

        with tempfile.TemporaryDirectory() as temp:
            budget = CallBudget(Path(temp) / 'journal', max_calls=1, max_cost='1', input_price='1',
                                output_price='1', input_reserve=8192, output_reserve=2048, model_id='test')
            try:
                manager = guarded_manager(settings(), budget, factory=factory)
                judge = MeteredMultiMetricJudge(manager)
                value = await judge.score(question='q', response='r', reference_answer='a', contexts=['c'],
                                          citations=['E1'], c65_confirmed=True, human_review_confirmed=True,
                                          cost_authorized=True, limiter=limiter, admission=admission,
                                          model_id='test')
                self.assertAlmostEqual(value.correctness, 0.9)
                self.assertAlmostEqual(value.citation_support, 1.0)
                self.assertEqual(budget.calls, 1)
            finally:
                budget.close()
                await limiter.release(admission)
        await client.aclose()
