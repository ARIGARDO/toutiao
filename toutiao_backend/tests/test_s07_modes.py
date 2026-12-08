"""S07 产品接入：模式路由与 Agent SSE 事件。"""
import json
import unittest
from contextlib import aclosing
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

import httpx
from fastapi import FastAPI

from models.users import User
from routers.ai_v1 import ai_user, router
from services.agent.routing import RouteDecision
from services.chat.streaming import stream_agent_answer


def parse(data):
    lines = data.decode().splitlines()
    return lines[0][7:], json.loads(lines[1][6:])


class AgentStreamTests(unittest.IsolatedAsyncioTestCase):
    async def test_agent_events_include_route_and_tools(self):
        class Execution:
            async def run(self, user, conversation, key, payload, operation):
                result = await operation('request-1')
                return {'duplicate': False, 'request_id': 'request-1',
                        'state': {'status': 'completed'}, 'result': result}

        class Service:
            async def answer(self, auth, conversation, request, *, request_id, on_event, on_delta=None, force_route=None):
                self.force_route = force_route
                await on_event('route', {'route': 'agent', 'source': 'requested_mode', 'reason': 'x'})
                await on_event('tool_start', {'tool': 'search_news', 'args': {'query': 'q'}})
                await on_event('tool_result', {'tool': 'search_news', 'status': 'ok',
                                               'summary': '1 条', 'evidence_count': 1})
                return {'status': 'complete', 'answer': '回答 [E1]',
                        'citations': [{'label': 'E1', 'title': 't', 'news_id': 1}],
                        'route': 'agent', 'tool_trace': [{'tool': 'search_news', 'status': 'ok'}],
                        'budget': {'decisions': 2, 'tool_calls': 1, 'elapsed_seconds': 1.2},
                        'usage': {'input_tokens': 10, 'output_tokens': 5, 'total_tokens': 15},
                        'usage_source': 'actual'}

        service = Service()
        events = [parse(item) async for item in stream_agent_answer(
            Execution(), service, user_id=1, authorization='token', conversation_id='c',
            key='a' * 16, payload={'request': {'question': 'q'}, 'force_route': 'agent'})]
        names = [event[0] for event in events]
        self.assertEqual(names, ['start', 'status', 'status', 'route', 'tool_start', 'tool_result',
                                 'sources', 'usage', 'tool_end', 'done'])
        self.assertEqual(events[3][1]['route'], 'agent')
        self.assertEqual(events[4][1]['tool'], 'search_news')
        self.assertEqual(events[-1][1]['result']['answer'], '回答 [E1]')
        self.assertEqual(service.force_route, 'agent')


class ModeRoutingTests(unittest.IsolatedAsyncioTestCase):
    def _app(self):
        app = FastAPI(); app.include_router(router)
        app.dependency_overrides[ai_user] = lambda: User(id=1)
        return app

    async def test_rag_mode_uses_existing_stream(self):
        app = self._app()
        class Execution:
            async def run(self, user, conversation, key, payload, operation):
                return {'duplicate': True, 'id': 'existing', 'status': 'completed'}
        with patch('routers.ai_v1.runtime.get', new=AsyncMock(return_value=(Execution(), None))), \
             patch('routers.ai_v1.runtime.get_agent', new=AsyncMock(return_value=object())), \
             patch('routers.ai_v1.ConversationStore.state', new=AsyncMock(return_value={'model_id':'test'})):
            async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url='http://test') as client:
                response = await client.post('/api/v1/ai/conversations/c/stream',
                                             headers={'Authorization': 't', 'Idempotency-Key': 'x' * 16},
                                             json={'question': '测试', 'mode': 'rag'})
        self.assertEqual(response.status_code, 200)
        self.assertIn('"duplicate":true', response.text)

    async def test_agent_mode_uses_agent_stream(self):
        app = self._app()
        class Execution:
            async def run(self, user, conversation, key, payload, operation):
                result = await operation('r1')
                return {'duplicate': False, 'request_id': 'r1', 'state': {'status': 'completed'},
                        'result': result}
        class Agent:
            router = SimpleNamespace(decide=AsyncMock(return_value=RouteDecision('agent', 'rule', 'x')))
            async def answer(self, auth, conversation, request, *, request_id, on_event, on_delta=None, force_route=None):
                await on_event('route', {'route': 'agent', 'source': 'requested_mode', 'reason': 'x'})
                return {'status': 'complete', 'answer': '回答', 'citations': [], 'route': 'agent',
                        'tool_trace': [], 'budget': {}, 'usage': None, 'usage_source': 'unknown'}
        with patch('routers.ai_v1.runtime.get', new=AsyncMock(return_value=(Execution(), None))), \
             patch('routers.ai_v1.runtime.get_agent', new=AsyncMock(return_value=Agent())), \
             patch('routers.ai_v1.ConversationStore.state', new=AsyncMock(return_value={'model_id':'test'})):
            async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url='http://test') as client:
                response = await client.post('/api/v1/ai/conversations/c/stream',
                                             headers={'Authorization': 't', 'Idempotency-Key': 'y' * 16},
                                             json={'question': '对比两篇报道', 'mode': 'agent'})
        self.assertEqual(response.status_code, 200)
        self.assertIn('event: route', response.text)

    async def test_auto_mode_routes_by_capability(self):
        app = self._app()
        class Execution:
            async def run(self, user, conversation, key, payload, operation):
                result = await operation('r1')
                return {'duplicate': False, 'request_id': 'r1', 'state': {'status': 'completed'},
                        'result': result}
        class Agent:
            router = SimpleNamespace(decide=AsyncMock(return_value=RouteDecision('agent', 'rule', 'multi')))
            async def answer(self, auth, conversation, request, *, request_id, on_event, on_delta=None, force_route=None):
                self.force_route = force_route
                return {'status': 'complete', 'answer': '回答', 'citations': [], 'route': 'agent',
                        'tool_trace': [], 'budget': {}, 'usage': None, 'usage_source': 'unknown'}
        agent = Agent()
        with patch('routers.ai_v1.runtime.get', new=AsyncMock(return_value=(Execution(), None))), \
             patch('routers.ai_v1.runtime.get_agent', new=AsyncMock(return_value=agent)), \
             patch('routers.ai_v1.ConversationStore.state', new=AsyncMock(return_value={'model_id':'test'})):
            async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url='http://test') as client:
                response = await client.post('/api/v1/ai/conversations/c/stream',
                                             headers={'Authorization': 't', 'Idempotency-Key': 'z' * 16},
                                             json={'question': '对比两篇报道', 'mode': 'auto'})
        self.assertEqual(response.status_code, 200)
        self.assertIsNone(agent.force_route)

    async def test_invalid_mode_rejected(self):
        app = self._app()
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url='http://test') as client:
            response = await client.post('/api/v1/ai/conversations/c/stream',
                                         headers={'Authorization': 't', 'Idempotency-Key': 'q' * 16},
                                         json={'question': '测试', 'mode': 'multi-agent'})
        self.assertEqual(response.status_code, 422)
