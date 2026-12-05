import unittest
from unittest.mock import Mock,patch
from evaluation.ragas_adapter import prepare_ragas_samples,ragas_dependency_status


class PreparationTests(unittest.TestCase):
    def test_mapping_retains_failed_and_unanswerable_ids(self):
        factory=Mock(return_value='dataset')
        rows=[{'id':'ok','status':'ok','answerable':True,'question':'问题',
               'response':'回答','reference_answer':'参考','retrieved_contexts':['证据']},
              {'id':'missing','status':'missing'}, {'id':'no','status':'ok','answerable':False}]
        result=prepare_ragas_samples(rows,dataset_factory=factory)
        self.assertEqual(result['sample_ids'],['ok'])
        self.assertEqual(result['samples'],[{'user_input':'问题','retrieved_contexts':['证据'],
                                           'response':'回答','reference':'参考'}])
        self.assertEqual(result['skipped'],[{'id':'missing','reason':'missing'},
                                            {'id':'no','reason':'unanswerable'}])
        factory.assert_called_once_with(result['samples'])
        self.assertEqual(result['dataset'],'dataset')

    def test_invalid_rows_are_not_silently_scored(self):
        for rows in ([],[{'id':'x','status':'bad'}],
                     [{'id':'x','status':'ok','answerable':True}],
                     [{'id':'x','status':'error'},{'id':'x','status':'timeout'}]):
            with self.subTest(rows=rows),self.assertRaises(ValueError): prepare_ragas_samples(rows)
        with self.assertRaises(ValueError): prepare_ragas_samples([{'id':'x','status':'missing'}],dataset_factory=42)

    def test_dependency_check_does_not_import_or_claim_compatibility(self):
        with patch('evaluation.ragas_adapter.importlib.util.find_spec',return_value=None):
            self.assertEqual(ragas_dependency_status(),'not_installed')
        with patch('evaluation.ragas_adapter.importlib.util.find_spec',return_value=object()):
            self.assertEqual(ragas_dependency_status(),'available_unverified')
