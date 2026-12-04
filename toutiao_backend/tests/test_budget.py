import unittest
from services.rag.budget import ConservativeCounter, allocate_budget


class BudgetTests(unittest.TestCase):
    def test_calibrated_estimator_and_dynamic_allocation(self):
        counter=ConservativeCounter()
        self.assertEqual(counter.messages([{'role':'user','content':'中'}]).tokens, 131)
        plan=allocate_budget('系统','问题',output_tokens=2048,tool_schema='{}')
        self.assertEqual(plan.effective_limit,8192)
        self.assertFalse(plan.exact)
        self.assertEqual(plan.history_tokens,1536)
        self.assertEqual(plan.fixed_tokens+plan.history_tokens+plan.evidence_tokens+
                         plan.output_tokens+plan.safety_tokens,8192)
        small=allocate_budget('a','b',model_capacity=3000,output_tokens=2048)
        self.assertEqual(small.effective_limit,3000)
        self.assertLess(small.history_tokens,1536)

    def test_reject_unsafe_inputs(self):
        for kwargs in ({'question':''}, {'question':'x'*9000}, {'question':'q','output_tokens':0},
                       {'question':'q','model_capacity':0}, {'question':'q','history_cap':True}):
            with self.assertRaises(ValueError):
                allocate_budget('system',**kwargs)
        with self.assertRaises(ValueError):
            ConservativeCounter().messages([{'role':'intruder','content':'x'}])
