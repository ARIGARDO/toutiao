import asyncio
from contextlib import asynccontextmanager
import json
import unittest
from unittest.mock import patch

import httpx
import httpx2
from langchain_core.messages import AIMessage, AIMessageChunk
from pydantic import BaseModel, ConfigDict

from config.llm_conf import ModelSettings
from services.llm import LLMError, ModelManager, official_model
from test_llm_conf import settings, settings_data

MESSAGES = [{'role': 'user', 'content': '人工测试：你好 🌏'}]
USAGE = {'input_tokens': 5, 'output_tokens': 2, 'total_tokens': 7}


class Answer(BaseModel):
    model_config = ConfigDict(extra='forbid', strict=True)
    value: int


class Query(BaseModel):
    model_config = ConfigDict(extra='forbid', strict=True)
    query: str


class Failure(Exception):
    def __init__(self, status):
        self.status_code = status
        super().__init__('secret-and-private-body-must-not-escape')


class FakeModel:
    def __init__(self, action=None, chunks=None):
        self.action = action if action is not None else AIMessage(content='回复', usage_metadata=USAGE)
        self.chunks = chunks if chunks is not None else ['你', '好']
        self.stream_closed = False

    def with_structured_output(self, schema, **kwargs): return self
    def bind_tools(self, tools): return self

    async def ainvoke(self, prompt):
        if isinstance(self.action, Exception): raise self.action
        if callable(self.action): return await self.action()
        return self.action

    async def astream(self, prompt):
        try:
            for value in self.chunks:
                if isinstance(value, Exception): raise value
                if isinstance(value, float):
                    await asyncio.sleep(value)
                else:
                    yield value if isinstance(value, AIMessageChunk) else AIMessageChunk(content=value)
        finally:
            self.stream_closed = True


class Factory:
    def __init__(self, *models):
        self.models = models or (FakeModel(),)
        self.calls = 0
        self.active = 0
        self.closed = 0

    @asynccontextmanager
    async def __call__(self, spec, policy):
        model = self.models[min(self.calls, len(self.models)-1)]
        self.calls += 1; self.active += 1
        try: yield model
        finally:
            self.active -= 1; self.closed += 1


def manager(factory, **policy):
    data = settings_data(); data['policy'] = {'retry_delay': 0.0, **policy}
    return ModelManager(settings(data), factory=factory)


class ManagerTests(unittest.IsolatedAsyncioTestCase):
    async def test_generate_and_unknown_usage(self):
        factory = Factory()
        result = await manager(factory).generate(MESSAGES)
        self.assertEqual(result.text, '回复'); self.assertEqual(result.usage, USAGE)
        self.assertEqual(result.usage_source, 'actual'); self.assertEqual(factory.active, 0)
        result = await manager(Factory(FakeModel(AIMessage(content='hi')))).generate(MESSAGES)
        self.assertIsNone(result.usage); self.assertEqual(result.usage_source, 'unknown')

    async def test_invalid_input_and_model_never_call_provider(self):
        factory = Factory(); service = manager(factory)
        for value in [None, [], 'text', [{}], [{'role':'tool','content':'x'}],
                      [{'role':'user','content':' '}], [{'role':'user','content':None}],
                      [{'role':'user','content':'x','unknown':1}], MESSAGES*101]:
            with self.subTest(value=str(value)[:40]), self.assertRaises(LLMError) as caught:
                await service.generate(value)
            self.assertEqual(caught.exception.code, 'invalid_input')
        for model_id in ['', ' ', 'unknown', 1, False]:
            with self.assertRaises(LLMError) as caught:
                await service.generate(MESSAGES, model_id=model_id)
            self.assertEqual(caught.exception.code, 'invalid_model')
        self.assertEqual(factory.calls, 0)

    async def test_message_size_boundaries(self):
        service=manager(Factory())
        self.assertEqual((await service.generate(MESSAGES*100)).text,'回复')
        self.assertEqual((await service.generate([{'role':'user','content':'中'*1000000}])).text,'回复')
        for messages in [[{'role':'user','content':'x'*1000001}],
                         [{'role':'user','content':'x'*500001}]*2]:
            with self.assertRaises(LLMError) as caught:
                await service.generate(messages)
            self.assertEqual(caught.exception.code,'invalid_input')

    async def test_empty_stream_has_no_success_terminal(self):
        fake=FakeModel(chunks=[]); factory=Factory(fake); received=[]
        with self.assertRaises(LLMError) as caught:
            async for chunk in manager(factory).stream(MESSAGES): received.append(chunk)
        self.assertEqual(caught.exception.code,'invalid_response')
        self.assertEqual(factory.calls,1); self.assertEqual(received,[])
        self.assertTrue(fake.stream_closed); self.assertEqual(factory.active,0)

    async def test_safe_retries_and_errors(self):
        for status, expected, attempts in [(429,'rate_limit',3),(503,'unavailable',3),
                                           (401,'authentication',1),(400,'invalid_request',1)]:
            factory = Factory(FakeModel(Failure(status)))
            with self.assertRaises(LLMError) as caught:
                await manager(factory).generate(MESSAGES)
            self.assertEqual(caught.exception.code, expected)
            self.assertNotIn('secret', str(caught.exception)); self.assertEqual(factory.calls, attempts)
            self.assertEqual(factory.calls, factory.closed)
        factory = Factory(FakeModel(Failure(429)), FakeModel())
        self.assertEqual((await manager(factory).generate(MESSAGES)).text, '回复')
        self.assertEqual(factory.calls, 2)

    async def test_total_deadline_includes_backoff(self):
        factory = Factory(FakeModel(Failure(429)))
        with self.assertRaises(LLMError) as caught:
            await manager(factory, total_timeout=0.02, retry_delay=0.1).generate(MESSAGES)
        self.assertEqual(caught.exception.code, 'timeout'); self.assertEqual(factory.calls, 1)

    async def test_nonrecoverable_empty_response(self):
        factory = Factory(FakeModel(AIMessage(content='')))
        with self.assertRaises(LLMError) as caught:
            await manager(factory).generate(MESSAGES)
        self.assertEqual(caught.exception.code, 'invalid_response'); self.assertEqual(factory.calls, 1)

    async def test_structured_output_and_invalid_schema(self):
        raw = AIMessage(content='{"value":3}', usage_metadata=USAGE)
        service = manager(Factory(FakeModel({'raw':raw, 'parsed': {'value':3}, 'parsing_error':None})))
        result = await service.structured(MESSAGES, Answer)
        self.assertEqual(result.structured.value, 3); self.assertEqual(result.usage, USAGE)
        factory = Factory(FakeModel({'raw':raw, 'parsed': {'value':'bad'}, 'parsing_error':None}))
        with self.assertRaises(LLMError) as caught:
            await manager(factory).structured(MESSAGES, Answer)
        self.assertEqual(caught.exception.code, 'invalid_response'); self.assertEqual(factory.calls, 1)
        with self.assertRaises(LLMError): await service.structured(MESSAGES, {})

    async def test_tool_arguments_are_validated_and_never_executed(self):
        reply = AIMessage(content='', tool_calls=[{'name':'Query','args':{'query':'人工文本'},'id':'test-call'}])
        result = await manager(Factory(FakeModel(reply))).tool_call(MESSAGES, [Query])
        self.assertEqual(result.tool_calls[0]['args'], {'query':'人工文本'})
        for calls in [[{'name':'Other','args':{},'id':'test'}], [{'name':'Query','args':{'query':None},'id':'test'}]]:
            with self.assertRaises(LLMError) as caught:
                await manager(Factory(FakeModel(AIMessage(content='', tool_calls=calls)))).tool_call(MESSAGES,[Query])
            self.assertEqual(caught.exception.code, 'invalid_response')
        for tools in [[], [Query,Query], [object], None]:
            with self.assertRaises(LLMError): await manager(Factory()).tool_call(MESSAGES,tools)

    async def test_capability_denial(self):
        data=settings_data(); data['models'][0]['capabilities']['streaming']=False
        factory=Factory(); service=ModelManager(settings(data),factory=factory)
        with self.assertRaises(LLMError) as caught:
            async for _ in service.stream(MESSAGES): pass
        self.assertEqual(caught.exception.code,'unsupported'); self.assertEqual(factory.calls,0)

    async def test_stream_deltas_usage_and_cleanup(self):
        fake=FakeModel(chunks=['你','好', AIMessageChunk(content='', usage_metadata=USAGE)])
        factory=Factory(fake)
        chunks=[c async for c in manager(factory).stream(MESSAGES)]
        self.assertEqual(''.join(c.text for c in chunks),'你好')
        self.assertTrue(chunks[-1].done); self.assertEqual(chunks[-1].usage,USAGE)
        self.assertTrue(fake.stream_closed); self.assertEqual(factory.active,0)

    async def test_stream_retry_before_text_only(self):
        factory=Factory(FakeModel(chunks=[Failure(429)]),FakeModel(chunks=['ok']))
        chunks=[c async for c in manager(factory).stream(MESSAGES)]
        self.assertEqual(''.join(c.text for c in chunks),'ok'); self.assertEqual(factory.calls,2)
        fake=FakeModel(chunks=['partial',Failure(429)]); factory=Factory(fake); chunks=[]
        with self.assertRaises(LLMError):
            async for c in manager(factory).stream(MESSAGES): chunks.append(c)
        self.assertEqual(factory.calls,1); self.assertFalse(any(c.done for c in chunks))
        self.assertTrue(fake.stream_closed)

    async def test_first_content_deadline_empty_chunks_do_not_reset(self):
        factory=Factory(FakeModel(chunks=['',0.05,'late']))
        with self.assertRaises(LLMError) as caught:
            async for _ in manager(factory, first_content_timeout=0.01).stream(MESSAGES): pass
        self.assertEqual(caught.exception.code,'timeout'); self.assertEqual(factory.calls,3)
        self.assertEqual(factory.active,0)

    async def test_cancel_and_early_close_release_resources(self):
        fake=FakeModel(chunks=['first',10.0]); factory=Factory(fake)
        stream=manager(factory).stream(MESSAGES)
        self.assertEqual((await anext(stream)).text,'first')
        task=asyncio.create_task(anext(stream)); await asyncio.sleep(0.01); task.cancel()
        with self.assertRaises(asyncio.CancelledError): await task
        self.assertTrue(fake.stream_closed); self.assertEqual(factory.active,0); self.assertEqual(factory.calls,1)
        fake=FakeModel(chunks=['first','next']); factory=Factory(fake)
        stream=manager(factory).stream(MESSAGES); await anext(stream); await stream.aclose()
        self.assertTrue(fake.stream_closed); self.assertEqual(factory.active,0)

    async def test_consumer_pause_does_not_cancel_consumer(self):
        factory=Factory(FakeModel(chunks=['first','second']))
        stream=manager(factory,total_timeout=0.01).stream(MESSAGES)
        await anext(stream)
        await asyncio.sleep(0.03)  # Must not receive a leaked timer cancellation.
        with self.assertRaises(LLMError) as caught:
            await anext(stream)
        self.assertEqual(caught.exception.code,'timeout')
        self.assertEqual(factory.active,0)

    async def test_stream_pulls_from_different_tasks(self):
        factory=Factory(FakeModel(chunks=['first','second']))
        stream=manager(factory,total_timeout=0.02).stream(MESSAGES)
        first=await asyncio.create_task(anext(stream))
        self.assertEqual(first.text,'first')
        await asyncio.sleep(0.03)
        with self.assertRaises(LLMError) as caught:
            await asyncio.create_task(anext(stream))
        self.assertEqual(caught.exception.code,'timeout')
        self.assertEqual(factory.active,0)

    async def test_cancel_generate_closes_clients_without_retry(self):
        async def slow():
            await asyncio.sleep(10)
        factory=Factory(FakeModel(action=slow))
        task=asyncio.create_task(manager(factory).generate(MESSAGES))
        await asyncio.sleep(0.01); task.cancel()
        with self.assertRaises(asyncio.CancelledError): await task
        self.assertEqual(factory.active,0); self.assertEqual(factory.calls,1)

    async def test_error_logs_do_not_echo_provider_body_or_prompt(self):
        factory=Factory(FakeModel(Failure(401)))
        with self.assertLogs('services.llm',level='WARNING') as logs:
            with self.assertRaises(LLMError) as caught:
                await manager(factory).generate(MESSAGES)
        self.assertNotIn('secret-and-private-body',str(caught.exception))
        self.assertNotIn('secret-and-private-body',' '.join(logs.output))
        self.assertNotIn(MESSAGES[0]['content'],' '.join(logs.output))

    async def test_concurrent_calls_keep_request_identity(self):
        factory=Factory(); service=manager(factory)
        values=await asyncio.gather(*(service.generate(MESSAGES) for _ in range(8)))
        self.assertEqual(len({v.request_id for v in values}),8)
        self.assertEqual(factory.active,0); self.assertEqual(factory.closed,8)


class OfficialAdapterTests(unittest.IsolatedAsyncioTestCase):
    async def test_structured_stream_uses_official_schema_and_preserves_chunks(self):
        requests=[]
        class Bytes(httpx.AsyncByteStream):
            async def __aiter__(self):
                for index,text in enumerate(('{"value":','3}')):
                    delta={'content':text}
                    if index==0: delta['role']='assistant'
                    chunk={'id':'synthetic','object':'chat.completion.chunk','choices':[
                        {'index':0,'delta':delta,'finish_reason':None}]}
                    yield ('data: '+json.dumps(chunk)+'\n\n').encode()
                    await asyncio.sleep(0)
                yield b'data: [DONE]\n\n'
        async def handler(request):
            requests.append(json.loads(request.content))
            return httpx.Response(200,headers={'Content-Type':'text/event-stream'},stream=Bytes())
        base=httpx.AsyncClient
        class Client(base):
            def __init__(self,**kwargs): super().__init__(**kwargs,transport=httpx.MockTransport(handler))
        service=ModelManager(settings())
        with patch.dict('os.environ',{'TEST_KEY':'synthetic-key'}),patch.object(httpx,'AsyncClient',Client):
            chunks=[c async for c in service.stream(MESSAGES,response_schema=Answer)]
        texts=[c.text for c in chunks if c.text]
        self.assertEqual(texts,['{"value":','3}'])
        self.assertTrue(chunks[-1].done)
        self.assertEqual(requests[0]['response_format']['type'],'json_schema')
        self.assertEqual(requests[0]['response_format']['json_schema']['schema']['required'],['value'])

    async def test_structured_stream_rejects_truncation_even_with_valid_json(self):
        class Bytes(httpx.AsyncByteStream):
            async def __aiter__(self):
                for delta,reason in [({'role':'assistant','content':'{"value":3}'},None),({},stop_reason)]:
                    chunk={'id':'synthetic','object':'chat.completion.chunk','choices':[
                        {'index':0,'delta':delta,'finish_reason':reason}]}
                    yield ('data: '+json.dumps(chunk)+'\n\n').encode()
                yield b'data: [DONE]\n\n'
        async def handler(request):
            return httpx.Response(200,headers={'Content-Type':'text/event-stream'},stream=Bytes())
        base=httpx.AsyncClient
        class Client(base):
            def __init__(self,**kwargs): super().__init__(**kwargs,transport=httpx.MockTransport(handler))
        service=ModelManager(settings())
        for stop_reason in ('length','content_filter','tool_calls'):
            events=[]
            with self.subTest(stop_reason=stop_reason),patch.dict('os.environ',{'TEST_KEY':'synthetic-key'}),patch.object(httpx,'AsyncClient',Client):
                with self.assertRaises(LLMError):
                    async for chunk in service.stream(MESSAGES,response_schema=Answer): events.append(chunk)
            self.assertTrue(any(chunk.text for chunk in events))
            self.assertFalse(any(chunk.done for chunk in events))

    async def test_official_adapters_and_owned_clients(self):
        for protocol in ['openai','anthropic']:
            http = httpx if protocol == 'openai' else httpx2
            real_async_client = http.AsyncClient
            observed=[]
            async def handler(request):
                observed.append(request)
                if protocol=='openai':
                    return http.Response(200,json={'id':'synthetic','model':'test-upstream','object':'chat.completion',
                        'choices':[{'index':0,'message':{'role':'assistant','content':'mock reply'},'finish_reason':'stop'}],
                        'usage':{'prompt_tokens':5,'completion_tokens':2,'total_tokens':7}})
                return http.Response(200,json={'id':'synthetic','type':'message','role':'assistant','model':'test-upstream',
                    'content':[{'type':'text','text':'mock reply'}],'stop_reason':'end_turn',
                    'usage':{'input_tokens':5,'output_tokens':2}})
            clients=[]
            class CapturedClient(real_async_client):
                def __init__(self, **kwargs):
                    super().__init__(**kwargs, transport=http.MockTransport(handler))
                    clients.append(self)
            data=settings_data(); data['models'][0]['protocol']=protocol
            service=ModelManager(settings(data))
            with patch.dict('os.environ',{'TEST_KEY':'synthetic-key'}),patch.object(http,'AsyncClient',CapturedClient):
                value=await service.generate(MESSAGES)
            self.assertEqual(value.text,'mock reply'); self.assertEqual(value.usage,USAGE)
            self.assertEqual(len(observed),1); self.assertTrue(all(c.is_closed for c in clients))
            self.assertEqual(observed[0].extensions['timeout']['connect'],10.0)
