import unittest
from services.rag.budget import ConservativeCounter, allocate_budget


class BudgetTests(unittest.TestCase):
    def test_unicode_envelopes_and_schema_are_explicit_estimates(self):
        counter=ConservativeCounter()
        values=['中文','English','12345','😀','a\u0301']
        messages=[{'role':'user','content':value} for value in values]
        result=counter.messages(messages)
        self.assertEqual(result.tokens,64+64*len(values)+sum(len(value.encode('utf-8')) for value in values))
        self.assertFalse(result.exact)
        plain=allocate_budget('系统','提问',tool_schema='')
        schema=allocate_budget('系统','提问',tool_schema='{"type":"object"}')
        self.assertEqual(schema.fixed_tokens-plain.fixed_tokens,len('{"type":"object"}'.encode()))
        self.assertEqual(schema.evidence_tokens,plain.evidence_tokens-len('{"type":"object"}'.encode()))

    def test_capacity_and_exact_fixed_boundary(self):
        base=allocate_budget('s','q',model_capacity=10000,output_tokens=1,safety_tokens=0,history_cap=0)
        self.assertEqual(base.effective_limit,10000)
        capacity=base.fixed_tokens+1
        exact=allocate_budget('s','q',model_capacity=capacity,output_tokens=1,safety_tokens=0,history_cap=0)
        self.assertEqual(exact.evidence_tokens,0)
        with self.assertRaises(ValueError):
            allocate_budget('s','q',model_capacity=capacity-1,output_tokens=1,safety_tokens=0)
        with self.assertRaises(ValueError):
            allocate_budget('s','😀'*40000,model_capacity=8192)

    def test_calibrated_estimator_and_dynamic_allocation(self):
        counter=ConservativeCounter()
        self.assertEqual(counter.messages([{'role':'user','content':'中'}]).tokens, 131)
        plan=allocate_budget('系统','问题',output_tokens=2048,tool_schema='{}')
        self.assertEqual(plan.effective_limit,32768)
        self.assertFalse(plan.exact)
        self.assertEqual(plan.history_tokens,1536)
        self.assertEqual(plan.fixed_tokens+plan.history_tokens+plan.evidence_tokens+
                         plan.output_tokens+plan.safety_tokens,32768)
        small=allocate_budget('a','b',model_capacity=3000,output_tokens=2048)
        self.assertEqual(small.effective_limit,3000)
        self.assertLess(small.history_tokens,1536)

    def test_reject_unsafe_inputs(self):
        for kwargs in ({'question':''}, {'question':'x'*40000}, {'question':'q','output_tokens':0},
                       {'question':'q','model_capacity':0}, {'question':'q','history_cap':True}):
            with self.assertRaises(ValueError):
                allocate_budget('system',**kwargs)
        with self.assertRaises(ValueError):
            ConservativeCounter().messages([{'role':'intruder','content':'x'}])
