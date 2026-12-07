"""SSE transport: deltas are provisional; either done or error terminates."""
import asyncio
import json
from dataclasses import asdict, is_dataclass
from .execution import OutcomeUnknown, _bounded_cleanup
from .limits import AdmissionRejected
from .requests import RequestConflict


def frame(event, data):
    if event not in {'start','status','delta','sources','usage','error','done',
                     'route','tool_start','tool_result','tool_end'}:
        raise ValueError('invalid event')
    def convert(value):
        if is_dataclass(value): return asdict(value)
        raise TypeError('unsupported event value')
    payload=json.dumps(data,ensure_ascii=False,separators=(',',':'),default=convert,allow_nan=False)
    return f'event: {event}\ndata: {payload}\n\n'.encode('utf-8')


async def stream_answer(execution, service, *, user_id, authorization, conversation_id, key, payload,
                        regenerate=False):
    queue=asyncio.Queue(maxsize=16)
    async def emit(event,data):
        await queue.put(frame(event,data))
    async def run():
        try:
            await emit('status',{'state':'pending'})
            async def operation(request_id):
                await emit('status',{'state':'generating','request_id':request_id})
                async def delta(text):
                    await execution.requests.append_partial(user_id,request_id,text)
                    await emit('delta',{'text':text,'provisional':True})
                if regenerate:
                    return await service.regenerate(authorization,conversation_id,request_id=request_id,on_delta=delta)
                return await service.answer(authorization,conversation_id,payload['request'],
                                            request_id=request_id,on_delta=delta)
            result=await execution.run(user_id,conversation_id,key,payload,operation)
            if result.get('duplicate'):
                await emit('done',{'duplicate':True,'request':result})
            else:
                value=result['result']
                if value.get('citations'):
                    await emit('sources',{'citations':value['citations'],'validated':True})
                await emit('usage',{'usage':value.get('usage'),
                                    'source':value.get('usage_source','unknown')})
                await emit('done',{'duplicate':False,'request_id':result['request_id'],
                                   'state':result['state'],'result':value})
        except asyncio.CancelledError:
            raise
        except AdmissionRejected as error:
            await emit('error',{'code':error.code})
        except RequestConflict:
            await emit('error',{'code':'request_conflict'})
        except LookupError:
            await emit('error',{'code':'not_found'})
        except OutcomeUnknown as error:
            await emit('error',{'code':'outcome_unknown','request_id':error.request_id})
        except TimeoutError:
            await emit('error',{'code':'timeout'})
        except Exception:
            await emit('error',{'code':'service_error'})
        finally:
            # Completion is signalled out of band so cancellation cannot block on a full queue.
            finished.set()
    finished=asyncio.Event()
    worker=None
    try:
        yield frame('start',{'provisional':True})
        worker=asyncio.create_task(run())
        while True:
            if finished.is_set() and queue.empty(): break
            get=asyncio.create_task(queue.get())
            finish=asyncio.create_task(finished.wait())
            try:
                done,_=await asyncio.wait({get,finish},return_when=asyncio.FIRST_COMPLETED)
            finally:
                for task in (get,finish):
                    if not task.done(): task.cancel()
            if get in done:
                yield get.result()
            else:
                if not queue.empty(): continue
                break
    finally:
        if worker is not None:
            worker.cancel()
            # A second cancellation could interrupt non-cancellable model work
            # while it is draining and release admission before it actually stops.
            await _bounded_cleanup(worker,cancel_on_timeout=False)


async def stream_agent_answer(execution, service, *, user_id, authorization, conversation_id, key,
                              payload, regenerate=False):
    """Agent 模式 SSE：在统一终态之外增加路由与工具开始/结果事件，不输出内部推理。"""
    queue = asyncio.Queue(maxsize=32)

    async def emit(event, data):
        await queue.put(frame(event, data))

    async def on_event(event, data):
        if event in {'route', 'tool_start', 'tool_result', 'tool_end'}:
            await emit(event, data)

    async def run():
        try:
            await emit('status', {'state': 'pending'})
            async def operation(request_id):
                await emit('status', {'state': 'generating', 'request_id': request_id})
                async def delta(text):
                    await execution.requests.append_partial(user_id, request_id, text)
                    await emit('delta', {'text': text, 'provisional': True})
                if regenerate:
                    return await service.regenerate(authorization, conversation_id,
                                                    request_id=request_id, on_event=on_event,
                                                    on_delta=delta)
                return await service.answer(authorization, conversation_id, payload['request'],
                                            request_id=request_id, on_event=on_event, on_delta=delta,
                                            force_route=payload.get('force_route'))
            result = await execution.run(user_id, conversation_id, key, payload, operation)
            if result.get('duplicate'):
                await emit('done', {'duplicate': True, 'request': result})
            else:
                value = result['result']
                if value.get('citations'):
                    await emit('sources', {'citations': value['citations'], 'validated': True})
                await emit('usage', {'usage': value.get('usage'),
                                     'source': value.get('usage_source', 'unknown')})
                await emit('tool_end', {'tool_calls': len(value.get('tool_trace') or []),
                                        'budget': value.get('budget')})
                await emit('done', {'duplicate': False, 'request_id': result['request_id'],
                                    'state': result['state'], 'result': value})
        except asyncio.CancelledError:
            raise
        except AdmissionRejected as error:
            await emit('error', {'code': error.code})
        except RequestConflict:
            await emit('error', {'code': 'request_conflict'})
        except LookupError:
            await emit('error', {'code': 'not_found'})
        except OutcomeUnknown as error:
            await emit('error', {'code': 'outcome_unknown', 'request_id': error.request_id})
        except TimeoutError:
            await emit('error', {'code': 'timeout'})
        except Exception:
            await emit('error', {'code': 'service_error'})
        finally:
            finished.set()

    finished = asyncio.Event()
    worker = None
    try:
        yield frame('start', {'provisional': True})
        worker = asyncio.create_task(run())
        while True:
            if finished.is_set() and queue.empty():
                break
            get = asyncio.create_task(queue.get())
            finish = asyncio.create_task(finished.wait())
            try:
                done, _ = await asyncio.wait({get, finish}, return_when=asyncio.FIRST_COMPLETED)
            finally:
                for task in (get, finish):
                    if not task.done():
                        task.cancel()
            if get in done:
                yield get.result()
            else:
                if not queue.empty():
                    continue
                break
    finally:
        if worker is not None:
            worker.cancel()
            await _bounded_cleanup(worker, cancel_on_timeout=False)
