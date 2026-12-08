import unittest
from datetime import datetime
from types import SimpleNamespace
from unittest.mock import AsyncMock
from zoneinfo import ZoneInfo

from models.users import User
from services.agent.budget import TaskBudget
from services.agent.service import AgentService, is_explicit_task_cancellation
from services.rag.query_analysis import QueryUnderstanding, understand_query

NOW = datetime(2026, 12, 8, tzinfo=ZoneInfo('Asia/Shanghai'))

def plan(**changes):
    values = {'question':'完整问题','route':'rag','action':'new','objectives':['回答'],
              'pending':[],'clarification':'','can_execute':True}
    values.update(changes)
    return QueryUnderstanding(**values)

class UnderstandingTests(unittest.IsolatedAsyncioTestCase):
    async def test_model_receives_history_pending_and_reference_time(self):
        response=plan(question='2023年8月发布的新闻', action='continue')
        manager=SimpleNamespace(settings=SimpleNamespace(select=lambda _:SimpleNamespace(
            capabilities=SimpleNamespace(context_window=None),max_output_tokens=512)),
            structured=AsyncMock(return_value=SimpleNamespace(structured=response,usage={'input_tokens':30,'output_tokens':12})))
        history=[{'role':'user','content':'介绍8月新闻'}, {'role':'assistant','content':'哪个年份？'}]
        pending={'question':'介绍8月新闻','pending':['年份']}
        budget=TaskBudget()
        actual=await understand_query('23年8月',history,pending,manager=manager,model_id='test',budget=budget,now=NOW)
        self.assertEqual(actual.question,'2023年8月发布的新闻')
        sent=manager.structured.await_args.args[0][-1]['content']
        for item in ('介绍8月新闻','哪个年份','23年8月','pending_task','2026-12-08'):
            self.assertIn(item,sent)
        self.assertEqual(budget.decisions,1)
        self.assertEqual(budget.input_tokens,30)

    def service(self, snapshot):
        service=AgentService.__new__(AgentService)
        service._category_names=AsyncMock(return_value=['科技','体育'])
        service._category_id=AsyncMock(return_value=7)
        service.model_id='test'; service.manager=SimpleNamespace(settings=SimpleNamespace(select=lambda _:None))
        service._authenticate=AsyncMock(return_value=User(id=9))
        service.memory=SimpleNamespace(snapshot=AsyncMock(return_value=snapshot))
        service.store=SimpleNamespace(begin_turn=AsyncMock(return_value={'message_id':'m','revision':1,'model_id':'test'}),
                                      commit_answer=AsyncMock(return_value={'message_id':'a'}))
        service._answer_agent=AsyncMock(return_value={'status':'complete','answer':'x'})
        service._answer_stats=AsyncMock(return_value={'status':'complete','answer':'x'})
        service.answer_service=SimpleNamespace(answer=AsyncMock(return_value={'status':'complete','answer':'x'}))
        return service

    async def test_routes_completed_goals_without_losing_user_turn(self):
        service=self.service({'messages':[],'pending_task':None})
        cases=[
            ('统计并介绍',plan(question='统计并介绍新闻',route='agent',objectives=['统计','介绍']), 'agent'),
            ('同类型汇总',plan(question='汇总同类型新闻',route='agent',objectives=['汇总']), 'agent'),
            ('改变分类',plan(question='汇总科技分类新闻',route='agent',action='modify'), 'agent'),
            ('改问另一件事',plan(question='另一件独立新闻',route='rag',action='new'), 'rag'),
            ('数字是多少',plan(question='新闻数量',route='stats'), 'stats'),
        ]
        from unittest.mock import patch
        for text, response, route in cases:
            with self.subTest(text=text), patch('services.agent.service.understand_query',new=AsyncMock(return_value=response)):
                await service.answer('token','conversation',{'question':text},now=NOW)
                target={'agent':service._answer_agent,'stats':service._answer_stats,'rag':service.answer_service.answer}[route]
                self.assertTrue(target.await_count)
                if route in {'agent','stats'}:
                    self.assertEqual(target.await_args.kwargs['original_question'],text)

    async def test_clarification_is_saved_as_owned_conversation_state(self):
        service=self.service({'messages':[], 'pending_task':None})
        p=plan(question='比较两条事件',route='agent',action='continue',objectives=['比较'],
               pending=['第二个对象'],clarification='请提供第二个事件。',can_execute=False)
        from unittest.mock import patch
        with patch('services.agent.service.understand_query',new=AsyncMock(return_value=p)):
            result=await service.answer('token','conversation',{'question':'比较这件事'},now=NOW,request_id='r')
        self.assertEqual(result['status'],'clarification_required')
        self.assertEqual(service.store.begin_turn.await_args.args[0],9)
        self.assertEqual(service.store.commit_answer.await_args.kwargs['task_state']['pending'],['第二个对象'])
        service._answer_agent.assert_not_awaited()

    async def test_original_time_scope_survives_understanding_for_both_routes(self):
        from unittest.mock import patch
        for route in ('agent', 'rag'):
            with self.subTest(route=route):
                service=self.service({'messages':[], 'pending_task':None})
                response=plan(question='社会民生新闻',route=route)
                with patch('services.agent.service.understand_query',new=AsyncMock(return_value=response)):
                    await service.answer('token','conversation',{'question':'汇总近期社会民生领域的新闻'},now=NOW)
                target=service._answer_agent if route=='agent' else service.answer_service.answer
                scope=target.await_args.kwargs['publication_scope']
                self.assertEqual(scope.source,'default_recent_seven_days')
                self.assertEqual((scope.end-scope.start).days,7)

    async def test_wrong_cancellation_does_not_discard_user_task(self):
        from unittest.mock import patch
        service=self.service({'messages':[], 'pending_task':None})
        mistaken=plan(question='取消', route='stats', action='cancel', can_execute=False,
                      stats_metric='publish_by_month', objectives=['统计'], clarification='')
        corrected=plan(question='按月统计一下新闻发布量',route='stats',stats_metric='publish_by_month')
        classifier=AsyncMock(side_effect=[mistaken,corrected])
        with patch('services.agent.service.understand_query',new=classifier):
            result=await service.answer('token','conversation',{'question':'按月统计一下新闻发布量'},now=NOW)
        self.assertEqual(result['status'],'complete')
        self.assertEqual(classifier.await_count,2)
        self.assertTrue(classifier.await_args.kwargs['correction'])
        self.assertEqual(service._answer_stats.await_args.args[2].question,'按月统计一下新闻发布量')
        service.store.commit_answer.assert_not_awaited()

    async def test_repeated_wrong_cancellation_preserves_composite_task(self):
        from unittest.mock import patch
        service=self.service({'messages':[], 'pending_task':None})
        mistaken=plan(question='取消',route='stats',action='cancel',can_execute=False)
        with patch('services.agent.service.understand_query',new=AsyncMock(return_value=mistaken)):
            await service.answer('token','conversation',{'question':'统计并介绍新闻'},now=NOW)
        self.assertEqual(service._answer_agent.await_args.args[2].question,'统计并介绍新闻')
        service._answer_stats.assert_not_awaited()

    async def test_explicit_cancellation_and_negation(self):
        from unittest.mock import patch
        pending={'question':'比较事件','pending':['对象']}
        service=self.service({'messages':[], 'pending_task':pending})
        proposed=plan(question='比较事件',action='cancel')
        self.assertFalse(is_explicit_task_cancellation('不要取消这个任务'))
        self.assertFalse(is_explicit_task_cancellation('介绍取消限制的新闻'))
        self.assertTrue(is_explicit_task_cancellation('请取消这个任务'))
        self.assertTrue(is_explicit_task_cancellation('这个事情算了吧'))
        self.assertTrue(is_explicit_task_cancellation('麻烦帮我把这个任务取消了'))
        with patch('services.agent.service.understand_query',new=AsyncMock(return_value=proposed)):
            result=await service.answer('token','conversation',{'question':'请取消这个任务'},now=NOW)
        self.assertEqual(result['answer'],'好的，已取消之前的任务。')
        self.assertNotIn('task_state',service.store.commit_answer.await_args.kwargs)

    async def test_cancel_without_pending_says_nothing_pending(self):
        from unittest.mock import patch
        service=self.service({'messages':[], 'pending_task':None})
        with patch('services.agent.service.understand_query',new=AsyncMock(return_value=plan(action='cancel'))):
            result=await service.answer('token','conversation',{'question':'取消'},now=NOW)
        self.assertEqual(result['answer'],'当前没有待取消的任务。')

    async def test_category_list_uses_database_path_and_persists_continuation(self):
        from unittest.mock import patch
        service=self.service({'messages':[], 'pending_task':None})
        service.sessions=object(); service.source=object()
        semantic=plan(question='逐条介绍科技新闻',route='catalog',category_name='科技',catalog_full_category=True,
                      catalog_detail='full',objectives=['列出','介绍'])
        catalogue={'status':'complete','answer':'第1页 [E1]', 'citations':[], 'total':50,
                   'category_name':'科技','page':1,'has_more':True}
        send=AsyncMock()
        with patch('services.agent.service.understand_query',new=AsyncMock(return_value=semantic)), \
             patch('services.agent.service.build_catalog',new=AsyncMock(return_value=catalogue)) as builder, \
             patch('services.agent.service.catalog_has_extra_filter',new=AsyncMock(return_value=False)):
            result=await service.answer('token','conversation',{'question':'详细介绍科技新闻'},now=NOW,on_delta=send)
        self.assertEqual(result['route'],'catalog')
        self.assertEqual(builder.await_args.kwargs['category_name'],'科技')
        self.assertEqual(builder.await_args.kwargs['detail'],'full')
        self.assertEqual(service.store.commit_answer.await_args.kwargs['task_state']['catalog']['page'],2)
        send.assert_awaited_once_with('第1页 [E1]')
        service._answer_agent.assert_not_awaited()

    async def test_catalog_scope_validator_can_prevent_broadening(self):
        from unittest.mock import patch
        service=self.service({'messages':[], 'pending_task':None})
        proposal=plan(question='整理科技类中人工智能新闻',route='catalog',category_name='科技',catalog_full_category=True)
        with patch('services.agent.service.understand_query',new=AsyncMock(return_value=proposal)), \
             patch('services.agent.service.catalog_has_extra_filter',new=AsyncMock(return_value=True)):
            await service.answer('token','conversation',{'question':proposal.question},now=NOW)
        self.assertEqual(service._answer_agent.await_args.args[2].question,proposal.question)
        self.assertEqual(service._answer_agent.await_args.args[2].category_id,7)

    async def test_catalog_does_not_drop_filters(self):
        from unittest.mock import patch
        service=self.service({'messages':[], 'pending_task':None})
        for proposal in (
            plan(question='整理2024年发布的科技新闻',route='catalog',category_name='科技',catalog_full_category=True),
            plan(question='整理科技分类的人工智能新闻',route='catalog',category_name='科技',catalog_full_category=False),
            plan(question='整理科技类中人工智能相关的新闻',route='catalog',category_name='人工智能',catalog_full_category=True),
        ):
            with self.subTest(question=proposal.question), patch('services.agent.service.understand_query',new=AsyncMock(return_value=proposal)):
                await service.answer('token','conversation',{'question':proposal.question},now=NOW)
        self.assertEqual(service._answer_agent.await_count,3)

    async def test_rag_upgrade_reuses_existing_turn_and_memory(self):
        service=self.service({'messages':[], 'pending_task':None})
        service._answer_agent.return_value={'status':'complete','route':'agent'}
        async def rag(*args,**kwargs):
            return await kwargs['on_insufficient']({'message_id':'m'},SimpleNamespace(messages=[]),
                  {'status':'insufficient','evidence':[{'id':'p'}]})
        service.answer_service.answer=AsyncMock(side_effect=rag)
        from unittest.mock import patch
        with patch('services.agent.service.understand_query',new=AsyncMock(return_value=plan(question='对比两篇新闻'))):
            result=await service.answer('token','conversation',{'question':'对比两篇新闻'},now=NOW)
        self.assertEqual(result['route'],'agent')
        self.assertEqual(service._answer_agent.await_args.kwargs['turn'],{'message_id':'m'})
        self.assertEqual(service._answer_agent.await_args.kwargs['initial_evidence'],[{'id':'p'}])
