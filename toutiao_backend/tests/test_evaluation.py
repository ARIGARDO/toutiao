import unittest
from decimal import Decimal
from evaluation.metrics import ranking_metrics
from evaluation.dataset import validate_dataset
from evaluation.runner import evaluate
from evaluation.estimate import estimate_cost, estimate_batch


def case(**kw):
    value={'id':'a','question':'测试','category':'事实','event_group':'e1','dataset_version':'v1',
           'split':'test','answerable':True,'reference_answer':'测试','time_condition':None,
           'evidence':[{'news_id':1,'evidence_id':'span1','start':0,'end':2,'grade':2}],
           'review_status':'verified','reviewer':'reviewer'}
    value.update(kw)
    return value


class EvaluationTests(unittest.TestCase):
    def test_metrics_dedup_fixed_k_and_unknown(self):
        result=ranking_metrics(['b','b','a','unknown'],{'a':2,'b':0},5)
        self.assertEqual(result['precision'],.2)
        self.assertEqual(result['recall'],1)
        self.assertEqual(result['mrr'],.5)
        self.assertEqual(result['unjudged'],1)
        self.assertEqual(ranking_metrics([],{},5)['status'],'no_positive_labels')
        for bad in (0,-1,True):
            with self.assertRaises(ValueError): ranking_metrics([],{},bad)

    def test_dataset_rejects_unverified_and_cross_split(self):
        with self.assertRaises(ValueError): validate_dataset([case(review_status='candidate')],require_verified=True)
        with self.assertRaises(ValueError): validate_dataset([case(),case(id='b',split='development')])
        with self.assertRaises(ValueError): validate_dataset([case(),case()])
        with self.assertRaises(ValueError): validate_dataset([case(answerable=False)])
        self.assertEqual(len(validate_dataset([case(turns=[{'question':'追问','answerable':True}])])[0].turns),1)

    def test_runner_retains_missing_and_failures(self):
        rows=evaluate([case(),case(id='b',event_group='e2')],[{'id':'a','status':'timeout'}])
        self.assertEqual([x['status'] for x in rows],['timeout','missing'])
        rows=evaluate([case()],[{'id':'a','status':'ok','news_ids':[1,1], 'evidence_ids':['span1']}])
        self.assertEqual(rows[0]['news']['5']['recall'],1)
        with self.assertRaises(ValueError): evaluate([case()],[{'id':'x','status':'ok'}])
        with self.assertRaises(ValueError): evaluate([case()],[{'id':'a','status':'timeout'},{'id':'a','status':'error'}])
        with self.assertRaises(ValueError): evaluate([case()],[],k_values=(5,5))
        unanswerable=case(answerable=False,evidence=[])
        result=evaluate([unanswerable],[{'id':'a','status':'ok','news_ids':[], 'evidence_ids':[]}])
        self.assertIsNone(result[0]['news']['5']['recall'])

    def test_cost_unknown_or_explicit(self):
        self.assertIsNone(estimate_cost(10,100,20,None,'1'))
        self.assertEqual(estimate_cost(10,100,20,'1','2'),Decimal('0.0014'))
        with self.assertRaises(ValueError): estimate_cost(1,1,1,'NaN','1')
        with self.assertRaises(ValueError): estimate_cost(1,1,1,None,'NaN')
        with self.assertRaises(ValueError): estimate_batch([],None,'-1')
        self.assertEqual(estimate_batch([{'input_tokens':100,'output_tokens':20},
                                        {'input_tokens':200,'output_tokens':40}],'1','2'),Decimal('0.00042'))
        self.assertIsNone(estimate_batch([],None,'1'))


class RagasAdapterTests(unittest.IsolatedAsyncioTestCase):
    async def test_guard_and_injected_evaluator(self):
        from evaluation.ragas_adapter import evaluate_with_ragas
        called=[]
        async def mock(rows):
            called.append(rows)
            return {'faithfulness':0.5}
        with self.assertRaises(PermissionError):
            await evaluate_with_ragas([{'id':'a'}],evaluator=mock,ragas_version='test',judge_model='mock')
        self.assertEqual(called,[])
        result=await evaluate_with_ragas([{'id':'a'}],evaluator=mock,ragas_version='test',judge_model='mock',authorized=True)
        self.assertFalse(result['semantic_truth_verified'])
        self.assertEqual(result['result']['faithfulness'],0.5)
