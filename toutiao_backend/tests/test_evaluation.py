import unittest
from decimal import Decimal
from evaluation.metrics import ranking_metrics
from evaluation.dataset import validate_dataset
from evaluation.runner import evaluate
from evaluation.estimate import estimate_cost, estimate_batch


def case(**kw):
    value={'id':'a','question':'测试','category':'事实','event_group':'e1','dataset_version':'v1',
           'split':'test','answerable':True,'reference_answer':'测试','time_condition':None,
           'evidence':[{'news_id':1,'evidence_id':'span1','start':0,'end':2,'grade':2,
                        'source_revision':'a'*64,'index_version':'v1','source_spans':[[0,1],[1,2]]}],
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
        missing=case(); missing['evidence'][0].pop('source_revision')
        with self.assertRaises(ValueError): validate_dataset([missing],require_verified=True)
        with self.assertRaises(ValueError): validate_dataset([case(answerable=False)])
        with self.assertRaises(ValueError): validate_dataset([case(reference_answer=None)])
        with self.assertRaises(ValueError): validate_dataset([case(answerable=False,evidence=[],reference_answer='答案')])
        self.assertEqual(len(validate_dataset([case(turns=[{'question':'追问','answerable':True}])])[0].turns),1)

    def test_verified_dataset_rejects_mixed_index_versions(self):
        first=case()
        second=case(id='b',event_group='e2')
        second['evidence'][0]['index_version']='v2'
        with self.assertRaises(ValueError): validate_dataset([first,second],require_verified=True)
        mixed=case()
        other=dict(mixed['evidence'][0],evidence_id='span2',index_version='v2')
        mixed['evidence'].append(other)
        with self.assertRaises(ValueError): validate_dataset([mixed],require_verified=True)

    def test_source_mapping_monotonic_allows_identical_spans(self):
        from evaluation.dataset import EvidenceLabel
        base=case()['evidence'][0]
        self.assertEqual(EvidenceLabel.model_validate(dict(base,source_spans=[[2,4],[2,4]])).source_spans,[[2,4],[2,4]])
        for spans in ([[3,4],[2,4]], [[1,4],[2,3]]):
            with self.assertRaises(ValueError): EvidenceLabel.model_validate(dict(base,source_spans=spans))

    def test_runner_retains_missing_and_failures(self):
        rows=evaluate([case(),case(id='b',event_group='e2')],[{'id':'a','status':'timeout'}])
        self.assertEqual([x['status'] for x in rows],['timeout','missing'])
        rows=evaluate([case()],[{'id':'a','status':'ok','news_ids':[1,1], 'evidence_ids':['span1'],'retrieval_depth':5}])
        self.assertEqual(rows[0]['news']['5']['recall'],1)
        unknown=evaluate([case()],[{'id':'a','status':'ok','news_ids':[1], 'evidence_ids':['span1']}])
        self.assertEqual(unknown[0]['news']['5']['status'],'unknown_retrieval_depth')
        with self.assertRaises(ValueError): evaluate([case()],[{'id':'x','status':'ok'}])
        with self.assertRaises(ValueError): evaluate([case()],[{'id':'a','status':'timeout'},{'id':'a','status':'error'}])
        with self.assertRaises(ValueError): evaluate([case()],[],k_values=(5,5))
        unanswerable=case(answerable=False,evidence=[],reference_answer=None)
        result=evaluate([unanswerable],[{'id':'a','status':'ok','news_ids':[], 'evidence_ids':[]}])
        self.assertEqual(result[0]['news']['5']['status'],'unknown_retrieval_depth')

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
        with self.assertRaises(PermissionError):
            await evaluate_with_ragas([{'id':'a'}],evaluator=mock,ragas_version='test',judge_model='mock',authorized=True)
        self.assertEqual(called,[])


class CandidateContractTests(unittest.TestCase):
    def candidate(self):
        return {'candidate_id':'c1','question':'测试问题','news_id':1,'point_id':'p1',
                'source_revision':'a'*64,'index_version':'v1','clean_start':0,'clean_end':2,
                'source_spans':[[0,1],[4,5]],'review_status':'candidate','answerable':'unknown',
                'reference_answer':None,'event_group':None,'split':None,'review_required':['manual']}

    def review(self):
        return {'reviewer':'human','category':'事实','event_group':'event1','dataset_version':'v1',
                'split':'test','answerable':True,'reference_answer':'测试','grade':2,
                'source_checked':True,'grouping_checked':True}

    def test_candidate_unknown_and_review_conversion(self):
        from evaluation.dataset import CandidateCase, reviewed_case
        source=self.candidate()
        self.assertEqual(CandidateCase.model_validate(source).answerable,'unknown')
        result=reviewed_case(source,self.review())
        self.assertEqual(result.review_status,'verified')
        self.assertEqual(result.evidence[0].source_spans,[[0,1],[4,5]])
        self.assertEqual(result.evidence[0].source_revision,'a'*64)
        self.assertEqual(source['review_status'],'candidate')
        for field in ('source_checked','grouping_checked','reviewer','grade'):
            bad=self.review(); bad.pop(field)
            with self.assertRaises(ValueError): reviewed_case(source,bad)
        bad=self.review(); bad['source_checked']=False
        with self.assertRaises(ValueError): reviewed_case(source,bad)
        bad=self.review(); bad.update(answerable=False,grade=0,reference_answer='不该存在')
        with self.assertRaises(ValueError): reviewed_case(source,bad)
        bad=self.candidate(); bad['source_spans']=[[0,1]]
        with self.assertRaises(ValueError): CandidateCase.model_validate(bad)

    def test_candidate_cannot_self_promote(self):
        from evaluation.dataset import CandidateCase, reviewed_case
        candidate=self.candidate(); candidate['review_status']='verified'
        with self.assertRaises(ValueError): CandidateCase.model_validate(candidate)
        with self.assertRaises(ValueError): reviewed_case(self.candidate(),{})


def fake_search(*, return_value=None, side_effect=None):
    from unittest.mock import AsyncMock
    from evaluation.executor import SearchAdapter
    value=AsyncMock(spec=SearchAdapter, return_value=return_value, side_effect=side_effect)
    value.mode='dense'
    return value


class ExecutorTests(unittest.IsolatedAsyncioTestCase):
    async def test_gates_timeouts_freeze_and_retrieval_depth(self):
        import asyncio, hashlib, json, tempfile
        from pathlib import Path
        from evaluation.executor import execute
        from unittest.mock import AsyncMock
        with tempfile.TemporaryDirectory() as temp:
            root=Path(temp); cases=root/'cases.jsonl'; output=root/'out.jsonl'
            cases.write_text(json.dumps(case())+'\n',encoding='utf8')
            digest=hashlib.sha256(cases.read_bytes()).hexdigest()
            adapter=fake_search(return_value={'status':'ok','news_ids':[1],'evidence_ids':['span1'],'retrieval_depth':5,'index_version':'v1','strategy':'dense'})
            args=dict(expected_sha256=digest,adapter=adapter,scheme='dense',c65_confirmed=True,
                      human_review_confirmed=True,cost_authorized=True)
            with self.assertRaises(PermissionError):
                await execute(cases,output,**{**args,'cost_authorized':False})
            with self.assertRaises(ValueError):
                await execute(cases,output,**{**args,'scheme':'bm25'})
            adapter.assert_not_awaited()
            invalid=root/'unverified'; invalid.write_text(json.dumps(case(review_status='candidate'))+'\n')
            with self.assertRaises(ValueError):
                await execute(invalid,output,**{**args,'expected_sha256':hashlib.sha256(invalid.read_bytes()).hexdigest()})
            adapter.assert_not_awaited()
            await execute(cases,output,**args)
            self.assertEqual(output.stat().st_mode & 0o777,0o600)
            prediction=json.loads(output.read_text())
            result=evaluate([case()],[prediction])[0]
            self.assertEqual(result['news']['5']['recall'],1)
            self.assertEqual(result['news']['20']['status'],'unsupported_retrieval_depth')
            from evaluation.executor import safe_result
            degraded=safe_result({'status':'ok','news_ids':[],'evidence_ids':[],'retrieval_depth':5,
                                  'index_version':'v1','strategy':'hybrid'},'v1','hybrid_rerank')
            self.assertEqual(degraded,{'status':'error','reason':'strategy_mismatch'})
            temporal=root/'temporal'; temporal.write_text(json.dumps(case(time_condition='2024'))+'\n')
            time_adapter=fake_search(return_value={'status':'ok'})
            await execute(temporal,root/'temporal-output',**{**args,'adapter':time_adapter,
                'expected_sha256':hashlib.sha256(temporal.read_bytes()).hexdigest()})
            self.assertEqual(json.loads((root/'temporal-output').read_text())['reason'],'time_constraint_unverified')
            time_adapter.assert_not_awaited()
            with self.assertRaises(FileExistsError): await execute(cases,output,**args)
            async def slow(_): await asyncio.sleep(1)
            await execute(cases,root/'timeout',**{**args,'adapter':fake_search(side_effect=slow),'timeout_seconds':0.001})
            self.assertEqual(json.loads((root/'timeout').read_text())['status'],'timeout')
            async def broken(_): raise RuntimeError('secret')
            await execute(cases,root/'failure',**{**args,'adapter':fake_search(side_effect=broken)})
            failure=json.loads((root/'failure').read_text())
            self.assertEqual(failure['status'],'error')
            self.assertNotIn('secret',str(failure))
            async def leak(_): return {'status':'ok','news_ids':[1],'evidence_ids':['span1'],
                                       'retrieval_depth':5,'index_version':'v1','answer':'private secret'}
            await execute(cases,root/'leak',**{**args,'adapter':fake_search(side_effect=leak)})
            leaked=(root/'leak').read_text()
            self.assertEqual(json.loads(leaked)['status'],'error')
            self.assertNotIn('private secret',leaked)
            async def secret_id(_): return {'status':'ok','news_ids':[1],
                                            'evidence_ids':['sk-secret-private'], 'retrieval_depth':5,'index_version':'v1'}
            await execute(cases,root/'secret-id',**{**args,'adapter':fake_search(side_effect=secret_id)})
            self.assertNotIn('sk-secret-private',(root/'secret-id').read_text())
            async def change(_):
                cases.write_text('{}',encoding='utf8')
                return {'status':'ok'}
            with self.assertRaises(ValueError): await execute(cases,root/'changed',**{**args,'adapter':fake_search(side_effect=change)})
            self.assertEqual(json.loads((root/'changed').read_text())['status'],'dataset_changed')

    async def test_search_adapter_uses_s03_and_rejects_wrong_index(self):
        from datetime import datetime, timezone
        from types import SimpleNamespace
        from unittest.mock import AsyncMock
        from evaluation.dataset import EvaluationCase
        from evaluation.executor import SearchAdapter
        coordinator=SimpleNamespace(search=AsyncMock(return_value={'status':'ok','index_version':'v1',
            'evidence':[{'id':'span1','payload':{'news_id':1}}]}))
        adapter=SearchAdapter(coordinator,now=datetime.now(timezone.utc),mode='dense')
        output=await adapter(EvaluationCase.model_validate(case()))
        self.assertEqual(output['retrieval_depth'],5)
        self.assertEqual(output['news_ids'],[1])
        self.assertEqual(coordinator.search.await_args.kwargs['top_k'],5)
        coordinator.search.return_value['index_version']='other'
        self.assertEqual((await adapter(EvaluationCase.model_validate(case())))['status'],'error')

    async def test_answer_adapter_reuses_s04_and_admission(self):
        import tempfile
        from pathlib import Path
        from types import SimpleNamespace
        from unittest.mock import AsyncMock, patch
        from evaluation.dataset import EvaluationCase
        from evaluation.executor import AnswerAdapter
        from evaluation.budget_guard import CallBudget
        from services.rag.search import SearchCoordinator
        from services.chat.execution import ChatExecution
        from tests.test_llm_conf import settings
        calls=SimpleNamespace(claim=AsyncMock(return_value={'id':'request'}),transition=AsyncMock(),
                              read=AsyncMock(return_value={'status':'completed','answer_version_id':'a'*32}))
        limiter=SimpleNamespace(lease_ms=300000,acquire=AsyncMock(return_value='lease'),
                                renew=AsyncMock(),release=AsyncMock())
        fake=SimpleNamespace(answer=AsyncMock(return_value={'status':'complete'}))
        with tempfile.TemporaryDirectory() as temp:
            budget=CallBudget(Path(temp)/'journal',max_calls=2,max_cost='1',input_price='1',output_price='1',
                              input_reserve=8192,output_reserve=2048,model_id='test')
            try:
                with patch('services.answer.AnswerService',return_value=fake):
                    adapter=AnswerAdapter(None,SearchCoordinator(SimpleNamespace(branches=SimpleNamespace(store=SimpleNamespace(version='v1',check_active=lambda:None)))),settings(),budget,ChatExecution(calls,limiter),
                        user_id=1,authorization='synthetic',conversation_for=AsyncMock(return_value='session'))
                    with self.assertRaises(PermissionError): await adapter(EvaluationCase.model_validate(case()))
                fake.answer.assert_not_awaited()
                limiter.acquire.assert_not_awaited()
                adapter.conversation_for.assert_not_awaited()
            finally: budget.close()

    async def test_global_index_applies_to_no_evidence_cases(self):
        import hashlib, json, tempfile
        from pathlib import Path
        from unittest.mock import AsyncMock
        from evaluation.executor import execute
        with tempfile.TemporaryDirectory() as tmp:
            root=Path(tmp); source=root/'cases'
            without=case(id='b',event_group='e2',answerable=False,evidence=[],reference_answer=None)
            source.write_text('\n'.join(json.dumps(x) for x in (case(),without))+'\n')
            digest=hashlib.sha256(source.read_bytes()).hexdigest()
            adapter=fake_search(side_effect=[{'status':'ok','news_ids':[],'evidence_ids':[],
                                            'retrieval_depth':5,'index_version':'v1','strategy':'dense'},
                                           {'status':'ok','news_ids':[],'evidence_ids':[],
                                            'retrieval_depth':5,'index_version':'wrong'}])
            args=dict(expected_sha256=digest,adapter=adapter,scheme='dense',c65_confirmed=True,
                      human_review_confirmed=True,cost_authorized=True)
            await execute(source,root/'out',**args)
            self.assertEqual([json.loads(x)['status'] for x in (root/'out').read_text().splitlines()],['ok','error'])
            adapter=fake_search(return_value={'status':'ok','news_ids':[],'evidence_ids':[], 'retrieval_depth':5})
            await execute(source,root/'missing',**{**args,'adapter':adapter})
            self.assertTrue(all(json.loads(x)['status']=='error' for x in (root/'missing').read_text().splitlines()))
            source.write_text(json.dumps(without)+'\n')
            args.update(expected_sha256=hashlib.sha256(source.read_bytes()).hexdigest())
            with self.assertRaises(ValueError): await execute(source,root/'no-version',**args)
            adapter=fake_search(return_value={'status':'ok','news_ids':[],'evidence_ids':[],
                                            'retrieval_depth':5,'index_version':'v1','strategy':'dense'})
            await execute(source,root/'explicit',**{**args,'adapter':adapter,'expected_index_version':'v1'})
            self.assertEqual(json.loads((root/'explicit').read_text())['status'],'ok')
            malicious=case(); malicious['evidence'][0]['index_version']='private secret'
            source.write_text(json.dumps(malicious)+'\n')
            args.update(expected_sha256=hashlib.sha256(source.read_bytes()).hexdigest(),adapter=adapter)
            adapter.reset_mock()
            with self.assertRaises(ValueError): await execute(source,root/'unsafe',**args)
            adapter.assert_not_awaited()
            self.assertFalse((root/'unsafe').exists())


class BudgetGuardTests(unittest.IsolatedAsyncioTestCase):
    async def test_calls_reserved_before_factory_and_no_retries(self):
        import tempfile
        from pathlib import Path
        from contextlib import asynccontextmanager
        from langchain_core.messages import AIMessage
        from types import SimpleNamespace
        from tests.test_llm_conf import settings
        from evaluation.budget_guard import CallBudget,guarded_manager
        count=[]
        @asynccontextmanager
        async def factory(spec,policy):
            count.append(policy.retries)
            yield SimpleNamespace(ainvoke=lambda prompt: reply())
        async def reply(): return AIMessage(content='人工回复')
        with tempfile.TemporaryDirectory() as temp:
            budget=CallBudget(Path(temp)/'journal',max_calls=1,max_cost='1',input_price='1',output_price='1',
                              input_reserve=8192,output_reserve=2048,model_id='test')
            try:
                manager=guarded_manager(settings(),budget,factory=factory)
                self.assertEqual((await manager.generate([{'role':'user','content':'测试'}])).text,'人工回复')
                self.assertEqual(count,[0])
                with self.assertRaises(Exception): await manager.generate([{'role':'user','content':'测试'}])
                self.assertEqual(count,[0])
                self.assertEqual(budget.calls,1)
                self.assertTrue(budget.stopped)  # no observed provider usage
                self.assertEqual((Path(temp)/'journal').stat().st_mode & 0o777,0o600)
            finally: budget.close()
    async def test_unknown_price_and_insufficient_budget_stop(self):
        import tempfile
        from pathlib import Path
        from evaluation.budget_guard import CallBudget,BudgetExceeded
        with tempfile.TemporaryDirectory() as temp:
            with self.assertRaises(ValueError):
                CallBudget(Path(temp)/'x',max_calls=1,max_cost='1',input_price=None,output_price='1',input_reserve=8192,output_reserve=2048,model_id='test')
            budget=CallBudget(Path(temp)/'y',max_calls=1,max_cost='0',input_price='1',output_price='1',input_reserve=8192,output_reserve=2048,model_id='test')
            try:
                with self.assertRaises(BudgetExceeded): await budget.reserve()
                self.assertEqual(budget.calls,0)
            finally: budget.close()

    async def test_judge_uses_same_shared_budget(self):
        import tempfile
        from pathlib import Path
        from contextlib import asynccontextmanager
        from langchain_core.messages import AIMessage
        from evaluation.judge import MeteredJudge,JudgeDecision
        from evaluation.budget_guard import CallBudget,guarded_manager
        from tests.test_llm_conf import settings
        observed=[]; factories=[]
        class FakeModel:
            def with_structured_output(self,*args,**kwargs): return self
            async def ainvoke(self,prompt):
                observed.append(prompt)
                return {'parsed':JudgeDecision(supported=True,reason='人工证据'),
                        'raw':AIMessage(content='x',usage_metadata={'input_tokens':10,'output_tokens':5,'total_tokens':15})}
        @asynccontextmanager
        async def factory(spec,policy):
            factories.append(1)
            yield FakeModel()
        with tempfile.TemporaryDirectory() as temp:
            budget=CallBudget(Path(temp)/'journal',max_calls=1,max_cost='1',input_price='1',output_price='1',
                              input_reserve=8192,output_reserve=2048,model_id='test')
            try:
                judge=MeteredJudge(guarded_manager(settings(),budget,factory=factory))
                args={'question':'人工问题','response':'人工回答','contexts':['人工证据'],
                      'c65_confirmed':True,'human_review_confirmed':True,'cost_authorized':True,
                      'limiter':None,'admission':None}
                with self.assertRaises(PermissionError): await judge.score(**{**args,'cost_authorized':False})
                self.assertEqual(budget.calls,0)
                with self.assertRaises(PermissionError): await judge.score(**args)
                self.assertEqual(budget.calls,0)
                self.assertEqual(len(observed),0)
                self.assertEqual(factories,[])
            finally: budget.close()

    async def test_priced_model_and_estimated_input_enforced_before_call(self):
        import tempfile
        from pathlib import Path
        from contextlib import asynccontextmanager
        from pydantic import BaseModel, Field
        from evaluation.budget_guard import CallBudget,guarded_manager,BudgetExceeded
        from tests.test_llm_conf import settings
        count=[]
        @asynccontextmanager
        async def factory(spec,policy):
            count.append(spec.id)
            yield None
        config=settings()
        pro=config.models[0].model_copy(update={'id':'pro'})
        config=config.model_copy(update={'models':config.models+(pro,)})
        class LargeSchema(BaseModel):
            value: str=Field(description='中'*3000)
        with tempfile.TemporaryDirectory() as temp:
            budget=CallBudget(Path(temp)/'journal',max_calls=5,max_cost='1',input_price='1',output_price='1',
                              input_reserve=8192,output_reserve=2048,model_id='test')
            try:
                manager=guarded_manager(config,budget,factory=factory)
                with self.assertRaises(BudgetExceeded):
                    await manager.generate([{'role':'user','content':'hello'}],model_id='pro')
                with self.assertRaises(BudgetExceeded):
                    await manager.generate([{'role':'user','content':'中'*3000}])
                with self.assertRaises(BudgetExceeded):
                    await manager.generate([{'role':'user','content':'中'*1000}]*3)
                with self.assertRaises(BudgetExceeded):
                    await manager.structured([{'role':'user','content':'测试'}],LargeSchema)
                self.assertEqual(count,[])
                self.assertEqual(budget.calls,0)
            finally: budget.close()

    async def test_answer_snapshot_judge_and_failure_are_preserved(self):
        import hashlib, json, tempfile
        from pathlib import Path
        from types import SimpleNamespace
        from unittest.mock import AsyncMock, patch
        from evaluation.executor import AnswerAdapter, execute
        from evaluation.budget_guard import CallBudget
        from services.rag.search import SearchCoordinator
        from services.chat.execution import ChatExecution
        from tests.test_llm_conf import settings
        requests=SimpleNamespace(claim=AsyncMock(return_value={'id':'request'}),transition=AsyncMock(),
                    read=AsyncMock(return_value={'status':'completed','answer_version_id':'a'*32}))
        limiter=SimpleNamespace(lease_ms=300000,acquire=AsyncMock(return_value='lease'),renew=AsyncMock(),release=AsyncMock())
        service=SimpleNamespace(answer=AsyncMock(return_value={'status':'complete'}))
        with tempfile.TemporaryDirectory() as temp:
            root=Path(temp); source=root/'dataset'; source.write_text(json.dumps(case())+'\n')
            budget=CallBudget(root/'journal',max_calls=2,max_cost='1',input_price='1',output_price='1',
                              input_reserve=8192,output_reserve=2048,model_id='test')
            judge_budget=CallBudget(root/'judge-journal',max_calls=1,max_cost='1',input_price='5',output_price='10',
                                    input_reserve=8192,output_reserve=2048,model_id='pro')
            try:
                config=settings(); pro=config.models[0].model_copy(update={'id':'pro'})
                judge_config=config.model_copy(update={'models':config.models+(pro,)})
                with patch('services.answer.AnswerService',return_value=service):
                    adapter=AnswerAdapter(None,SearchCoordinator(SimpleNamespace(branches=SimpleNamespace(store=SimpleNamespace(version='v1',check_active=lambda:None)))),settings(),budget,ChatExecution(requests,limiter),
                        user_id=1,authorization='secret',conversation_for=AsyncMock(return_value='session'),judge_enabled=True,
                        judge_settings=judge_config,judge_budget=judge_budget)
                self.assertEqual(adapter.max_total_calls,3)
                adapter._snapshot=AsyncMock(return_value=('private answer',['private evidence']))
                with patch('evaluation.judge.MeteredJudge.score',new=AsyncMock(return_value=SimpleNamespace(supported=True))) as score:
                    await execute(source,root/'out',expected_sha256=hashlib.sha256(source.read_bytes()).hexdigest(),
                        adapter=adapter,scheme='answer',c65_confirmed=True,human_review_confirmed=True,cost_authorized=True)
                row=json.loads((root/'out').read_text())
                self.assertEqual((row['judge_status'],row['judge_supported']),('ok',True))
                self.assertNotIn('private',(root/'out').read_text())
                self.assertEqual(score.await_args.kwargs['response'],'private answer')
                self.assertEqual(score.await_args.kwargs['admission'],'lease')
                self.assertEqual(score.await_args.kwargs['model_id'],'pro')
                with patch('evaluation.judge.MeteredJudge.score',new=AsyncMock(side_effect=TimeoutError)):
                    await execute(source,root/'timeout-judge',expected_sha256=hashlib.sha256(source.read_bytes()).hexdigest(),
                        adapter=adapter,scheme='answer',c65_confirmed=True,human_review_confirmed=True,cost_authorized=True)
                row=json.loads((root/'timeout-judge').read_text())
                self.assertEqual((row['judge_status'],row['answer_version_id']),('timeout','a'*32))
                adapter.index_store.version='wrong'
                count=service.answer.await_count
                await execute(source,root/'wrong-before',expected_sha256=hashlib.sha256(source.read_bytes()).hexdigest(),
                    adapter=adapter,scheme='answer',c65_confirmed=True,human_review_confirmed=True,cost_authorized=True)
                self.assertEqual(json.loads((root/'wrong-before').read_text())['reason'],'index_version_unavailable_or_mismatch')
                self.assertEqual(service.answer.await_count,count)
                adapter.index_store.version='v1'
                seen=[]
                def switch_alias():
                    seen.append(1)
                    if len(seen)==2: raise ValueError('alias switched')
                adapter.index_store.check_active=switch_alias
                await execute(source,root/'changed-after',expected_sha256=hashlib.sha256(source.read_bytes()).hexdigest(),
                    adapter=adapter,scheme='answer',c65_confirmed=True,human_review_confirmed=True,cost_authorized=True)
                changed=json.loads((root/'changed-after').read_text())
                self.assertEqual(changed['status'],'error')
                self.assertEqual(changed['reason'],'index_version_unavailable_or_mismatch')
            finally: budget.close(); judge_budget.close()

    async def test_snapshot_query_is_user_and_conversation_scoped(self):
        from types import SimpleNamespace
        from unittest.mock import AsyncMock,MagicMock
        from evaluation.executor import AnswerAdapter
        session=MagicMock()
        session.execute=AsyncMock(side_effect=[SimpleNamespace(scalar_one_or_none=lambda:SimpleNamespace(content='answer')),
                          SimpleNamespace(scalars=lambda:SimpleNamespace(all=lambda:[SimpleNamespace(text='context')]))])
        context=MagicMock(); context.__aenter__=AsyncMock(return_value=session); context.__aexit__=AsyncMock()
        adapter=object.__new__(AnswerAdapter); adapter.user_id=7; adapter.sessions=lambda:context
        response,contexts=await adapter._snapshot('conversation','version')
        self.assertEqual((response,contexts),('answer',['context']))
        bindings=session.execute.await_args_list[0].args[0].compile().params
        self.assertIn(7,bindings.values())
        self.assertIn('conversation',bindings.values())
        self.assertIn('version',bindings.values())

    async def test_judge_lease_lost_blocks_model(self):
        import tempfile
        from pathlib import Path
        from unittest.mock import AsyncMock
        from evaluation.budget_guard import CallBudget,guarded_manager
        from evaluation.judge import MeteredJudge
        from services.chat.limits import ChatLimiter,Admission,AdmissionRejected
        from tests.test_llm_conf import settings
        redis=type('FakeRedis',(),{})(); redis.eval=AsyncMock(return_value=0)
        limiter=ChatLimiter(redis)
        with tempfile.TemporaryDirectory() as temp:
            budget=CallBudget(Path(temp)/'journal',max_calls=1,max_cost='1',input_price='1',output_price='1',
                              input_reserve=8192,output_reserve=2048,model_id='test')
            try:
                manager=guarded_manager(settings(),budget)
                with self.assertRaises(AdmissionRejected):
                    await MeteredJudge(manager).score(question='人工问题',response='人工回答',contexts=['人工证据'],
                        c65_confirmed=True,human_review_confirmed=True,cost_authorized=True,
                        limiter=limiter,admission=Admission(token='synthetic',user_key='test'))
                self.assertEqual(budget.calls,0)
            finally: budget.close()

    async def test_independent_judge_budget_prices_models_separately(self):
        import tempfile
        from pathlib import Path
        from contextlib import asynccontextmanager
        from langchain_core.messages import AIMessage
        from tests.test_llm_conf import settings
        from evaluation.budget_guard import CallBudget,guarded_manager
        called=[]
        class Fake:
            async def ainvoke(self,prompt):
                return AIMessage(content='人工回复',usage_metadata={'input_tokens':10,'output_tokens':5,'total_tokens':15})
        @asynccontextmanager
        async def factory(spec,policy):
            called.append(spec.id)
            yield Fake()
        config=settings(); pro=config.models[0].model_copy(update={'id':'pro'})
        config=config.model_copy(update={'models':config.models+(pro,)})
        with tempfile.TemporaryDirectory() as temp:
            first=CallBudget(Path(temp)/'first',max_calls=2,max_cost='1',input_price='1',output_price='1',
                             input_reserve=8192,output_reserve=2048,model_id='test')
            second=CallBudget(Path(temp)/'second',max_calls=1,max_cost='1',input_price='5',output_price='10',
                              input_reserve=8192,output_reserve=2048,model_id='pro')
            try:
                await guarded_manager(config,first,factory=factory).generate([{'role':'user','content':'测试'}],model_id='test')
                await guarded_manager(config,second,factory=factory).generate([{'role':'user','content':'测试'}],model_id='pro')
                self.assertEqual(called,['test','pro'])
                self.assertEqual((first.calls,second.calls),(1,1))
                self.assertGreater(second.reserved,first.reserved)
                with self.assertRaises(ValueError):
                    CallBudget(Path(temp)/'unknown',max_calls=1,max_cost='1',input_price=None,output_price='1',
                               input_reserve=8192,output_reserve=2048,model_id='pro')
            finally: first.close(); second.close()
