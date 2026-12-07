"""Coordinate durable idempotency, Redis leases and bounded AI work."""
import asyncio
from contextlib import suppress
from .requests import RequestConflict
from .guard import RequestGuard,guard_scope

_CLEANUP_TIMEOUT=3


def _consume(task):
    with suppress(asyncio.CancelledError,Exception):
        task.result()


async def _bounded_cleanup(task, *, cancel_on_timeout=True):
    done,_=await asyncio.wait({task},timeout=_CLEANUP_TIMEOUT)
    if done:
        _consume(task)
    else:
        if cancel_on_timeout:
            task.cancel()
        task.add_done_callback(_consume)


class OutcomeUnknown(RuntimeError):
    def __init__(self,request_id,state=None):
        self.request_id=request_id
        self.state=state
        super().__init__('commit outcome requires authoritative request lookup')


_CAPABILITY_KEY=object()


class ActiveAdmission:
    """A live operation lease, invalidated when its owned task exits."""
    def __init__(self,key,limiter,admission):
        if key is not _CAPABILITY_KEY: raise PermissionError('owned admission required')
        self._limiter=limiter; self._admission=admission; self._active=True

    async def verify(self):
        from .limits import ChatLimiter,Admission
        if not self._active or not isinstance(self._limiter,ChatLimiter) or not isinstance(self._admission,Admission):
            raise PermissionError('live Redis admission required')
        await self._limiter.renew(self._admission)
        if not self._active: raise PermissionError('admission expired')


class ChatExecution:
    def __init__(self,requests,limiter,*,deadline=180,heartbeat_interval=30):
        if (type(deadline) is not int or not 1<=deadline<=180 or
                type(heartbeat_interval) is not int or heartbeat_interval<=0 or
                limiter.lease_ms < (deadline+60)*1000 or heartbeat_interval*3000>=limiter.lease_ms):
            raise ValueError('invalid request deadline or lease')
        self.requests=requests; self.limiter=limiter
        self.deadline=deadline; self.heartbeat_interval=heartbeat_interval

    async def run(self,user_id,conversation_id,key,payload,operation,*,with_admission=False,with_capability=False):
        if type(with_admission) is not bool: raise ValueError('invalid admission callback mode')
        if type(with_capability) is not bool or (with_capability and not with_admission): raise ValueError('invalid capability mode')
        deadline_at=asyncio.get_running_loop().time()+self.deadline
        return await asyncio.wait_for(self._run(user_id,conversation_id,key,payload,operation,deadline_at,with_admission,with_capability),
                                      timeout=self.deadline)

    async def _run(self,user_id,conversation_id,key,payload,operation,deadline_at,with_admission,with_capability):
        request=await self.requests.claim(user_id,conversation_id,key,payload)
        if request.get('duplicate'):
            return {'duplicate':True,**request}
        request_id=request['id']; admission=None; work=None; heartbeat=None; generating=False
        stop_heartbeat=asyncio.Event()
        guard=RequestGuard(request_id)
        try:
            admission=await self.limiter.acquire(user_id,key)
            async def maintain():
                nonlocal generating
                while not stop_heartbeat.is_set():
                    await asyncio.sleep(self.heartbeat_interval)
                    if stop_heartbeat.is_set(): break
                    await self.limiter.renew(admission)
                    if stop_heartbeat.is_set(): break
                    if generating:
                        try:
                            await self.requests.heartbeat(user_id,request_id)
                        except RequestConflict:
                            state=await self.requests.read(user_id,request_id)
                            if state['status']!='completed': raise
                            generating=False
            heartbeat=asyncio.create_task(maintain())
            await self.requests.transition(user_id,request_id,'pending','generating')
            generating=True
            await self.limiter.renew(admission)
            if heartbeat.done(): await heartbeat
            async def guarded_operation():
                with guard_scope(guard):
                    capability=ActiveAdmission(_CAPABILITY_KEY,self.limiter,admission) if with_capability else None
                    try:
                        return await operation(request_id,capability if with_capability else admission) if with_admission else await operation(request_id)
                    finally:
                        if capability is not None: capability._active=False
            work=asyncio.create_task(guarded_operation())
            done,_=await asyncio.wait({work,heartbeat},
                                      return_when=asyncio.FIRST_COMPLETED)
            if heartbeat in done:
                await heartbeat
                raise RuntimeError('lease heartbeat stopped')
            result=await work
            state=await self.requests.read(user_id,request_id)
            if state['status']=='generating':
                code=result.get('status') if isinstance(result,dict) else None
                await self.requests.finish_without_answer(user_id,request_id,code or 'service_error')
            elif state['status']!='completed':
                raise RequestConflict('request did not complete')
            return {'duplicate':False,'request_id':request_id,'result':result,'state':await self.requests.read(user_id,request_id)}
        except BaseException as error:
            uncertain=guard.revoke()
            # Propagate cancellation immediately; the irrevocable guard already fences
            # late commits while database state confirmation is in progress.
            if work is not None and not work.done():
                work.cancel()
            # Fence database completion before waiting for cancellation cleanup.
            try:
                if uncertain: raise RuntimeError('commit already in flight')
                state=await asyncio.wait_for(self.requests.read(user_id,request_id),timeout=3)
                if state['status'] in {'pending','generating'}:
                    timed_out=asyncio.get_running_loop().time()>=deadline_at
                    terminal=('interrupted' if timed_out else 'cancelled' if isinstance(error,asyncio.CancelledError) else
                              'interrupted' if isinstance(error,TimeoutError) else 'failed')
                    if state['status']=='pending' and terminal=='interrupted': terminal='failed'
                    await asyncio.wait_for(self.requests.transition(user_id,request_id,state['status'],terminal),timeout=3)
            except Exception:
                pass  # Recovery can mark stale records interrupted after a crash.
            if work is not None:
                with suppress(asyncio.CancelledError,Exception):
                    await work
            if uncertain:
                try:
                    state=await asyncio.wait_for(self.requests.read(user_id,request_id),timeout=3)
                except Exception:
                    state=None
                raise OutcomeUnknown(request_id,state) from None
            raise
        finally:
            stop_heartbeat.set()
            if heartbeat is not None:
                heartbeat.cancel()
                await _bounded_cleanup(heartbeat)
            if admission is not None:
                # TTL is the fail-safe if Redis is unavailable or release hangs.
                await _bounded_cleanup(asyncio.create_task(self.limiter.release(admission)))
