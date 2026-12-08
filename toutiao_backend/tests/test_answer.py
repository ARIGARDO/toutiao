import unittest
from types import SimpleNamespace
from datetime import datetime
from unittest.mock import AsyncMock, MagicMock, patch
from pydantic import ValidationError
from models.users import User
from services.answer import AnswerRequest, AnswerService
from services.rag.evidence import EvidenceRegistry
from config.db_conf import async_engine


class AnswerBoundaryTests(unittest.IsolatedAsyncioTestCase):
    def test_database_logging_hides_parameters(self):
        self.assertTrue(async_engine.sync_engine.hide_parameters)

    async def test_request_cannot_override_authenticated_user(self):
        with self.assertRaises(ValidationError):
            AnswerRequest.model_validate({'question':'测试','user_id':2})
        service=AnswerService(AsyncMock(),SimpleNamespace(),SimpleNamespace())
        for principal in (None,SimpleNamespace(id=1),User(id=1),''):
            with self.assertRaises(PermissionError):
                await service.answer(principal,'x',{'question':'测试'})

    async def test_service_failure_is_not_no_evidence(self):
        spec=SimpleNamespace(capabilities=SimpleNamespace(context_window=8192),max_output_tokens=256)
        manager=SimpleNamespace(settings=SimpleNamespace(select=lambda _:spec))
        search=SimpleNamespace(search=AsyncMock(return_value={'status':'service_error','reason':'qdrant'}))
        service=AnswerService(None,manager,search)
        session=MagicMock()
        session.__aenter__=AsyncMock(return_value=object())
        session.__aexit__=AsyncMock(return_value=None)
        service.store=SimpleNamespace(sessions=lambda:session,
                                      begin_turn=AsyncMock(return_value={'revision':1,'model_id':'test','message_id':'x'}),
                                      state=AsyncMock(return_value={'revision':1,'model_id':'test'}))
        service.memory=SimpleNamespace(prepare=AsyncMock(return_value=SimpleNamespace(summary=None,messages=(),tokens=0)))
        with patch('services.answer.get_current_user',new_callable=AsyncMock,return_value=User(id=1)):
            result=await service.answer('token','session',{'question':'新闻'})
        self.assertEqual(result['status'],'service_error')
        self.assertEqual(service.store.begin_turn.await_args.args[0],1)

    async def test_coverage_response_is_saved_and_keeps_original_time_scope(self):
        from services.rag.temporal import parse_time
        from zoneinfo import ZoneInfo
        now=datetime(2026,12,8,tzinfo=ZoneInfo('Asia/Shanghai'))
        scope=parse_time('近期新闻',now=now)
        spec=SimpleNamespace(capabilities=SimpleNamespace(context_window=8192),max_output_tokens=256)
        manager=SimpleNamespace(settings=SimpleNamespace(select=lambda _:spec))
        result={'status':'out_of_coverage','coverage':{'end':'2025-09-22T02:30:00+00:00'},
                'time_source':'default_recent_seven_days'}
        search=SimpleNamespace(search=AsyncMock(return_value=result))
        service=AnswerService(None,manager,search)
        service._authenticate=AsyncMock(return_value=User(id=1))
        service.store=SimpleNamespace(begin_turn=AsyncMock(return_value={'revision':1,'model_id':'test','message_id':'x'}),
            state=AsyncMock(return_value={'revision':1,'model_id':'test'}),
            commit_answer=AsyncMock(return_value={'message_id':'a'}))
        service.memory=SimpleNamespace(prepare=AsyncMock(return_value=SimpleNamespace(summary=None,messages=(),tokens=0)))
        with patch('services.answer.resolve_reference',new=AsyncMock(return_value={'reference':None,'status':'not_needed'})):
            answer=await service.answer('token','session',{'question':'近期新闻'},now=now,
                                        effective_question='新闻',publication_scope=scope)
        self.assertEqual(search.search.await_args.kwargs['publication_scope'],scope)
        self.assertIn('2025年09月22日',answer['answer'])
        self.assertEqual(service.store.commit_answer.await_args.args[3],answer['answer'])

    async def test_regeneration_freezes_time_and_rejects_changed_scope(self):
        spec=SimpleNamespace(capabilities=SimpleNamespace(context_window=8192),max_output_tokens=256)
        manager=SimpleNamespace(settings=SimpleNamespace(select=lambda _:spec))
        service=AnswerService(None,manager,SimpleNamespace())
        scope={'news_id':1,'category_id':None,'rewrite':False,
               'reference_time':'2026-03-01T15:00:00+08:00',
               '_resolved':{'criteria':None,'time_kind':'publication'}}
        turn={'question':'昨天发布的新闻','request_scope':scope,'revision':1,'model_id':'test',
              'message_id':'a','question_sequence':1,'answer_sequence':2}
        service.store=SimpleNamespace(regeneration_state=AsyncMock(return_value=turn))
        service._authenticate=AsyncMock(return_value=User(id=1))
        service._run=AsyncMock(return_value={'status':'ok'})
        await service.regenerate('token','session')
        self.assertEqual(service._run.await_args.kwargs['now'],datetime.fromisoformat(scope['reference_time']))
        self.assertTrue(service._run.await_args.kwargs['regenerate'])
        scope.pop('reference_time')
        with self.assertRaises(ValueError):
            await service.regenerate('token','session')
