import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch
from pydantic import ValidationError
from models.users import User
from services.answer import AnswerRequest, AnswerService
from services.rag.evidence import EvidenceRegistry


class AnswerBoundaryTests(unittest.IsolatedAsyncioTestCase):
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
