import asyncio
import unittest
from unittest.mock import patch
from services.chat.execution import ChatExecution,OutcomeUnknown
from services.chat.guard import begin_commit,check_request
from services.chat.requests import RequestConflict


class Requests:
    def __init__(self): self.rows={}; self.counter=0
    async def claim(self,user,conversation,key,payload):
        if key in self.rows: return {'id':key,'status':self.rows[key],'duplicate':True}
        self.rows[key]='pending'; return {'id':key,'status':'pending'}
    async def read(self,user,key): return {'id':key,'status':self.rows[key]}
    async def transition(self,user,key,expected,status):
        if self.rows[key]!=expected: raise RequestConflict('changed')
        self.rows[key]=status
    async def heartbeat(self,user,key):
        if self.rows[key]!='generating': raise RequestConflict('changed')
    async def finish_without_answer(self,user,key,code): self.rows[key]='failed'


class Limiter:
    lease_ms=300000
    def __init__(self): self.released=0; self.renewed=0; self.fail_renew=False
    async def acquire(self,user,key): return key
    async def renew(self,admission):
        self.renewed+=1
        if self.fail_renew and self.renewed>1: raise RuntimeError('lost')
    async def release(self,admission): self.released+=1


class ExecutionTests(unittest.IsolatedAsyncioTestCase):
    async def test_duplicate_and_atomic_completion(self):
        requests=Requests(); limiter=Limiter(); execution=ChatExecution(requests,limiter,deadline=1,heartbeat_interval=1)
        async def operation(key): requests.rows[key]='completed'; return {'answer':'ok'}
        result=await execution.run(1,'conv','a',{},operation)
        self.assertEqual(result['state']['status'],'completed')
        self.assertTrue((await execution.run(1,'conv','a',{},operation))['duplicate'])
        self.assertEqual(limiter.released,1)

    async def test_timeout_cancels_work_and_releases(self):
        requests=Requests(); limiter=Limiter(); execution=ChatExecution(requests,limiter,deadline=1,heartbeat_interval=1)
        stopped=asyncio.Event()
        async def operation(key):
            try: await asyncio.sleep(10)
            finally: stopped.set()
        with self.assertRaises(TimeoutError): await execution.run(1,'conv','b',{},operation)
        self.assertTrue(stopped.is_set())
        self.assertEqual(requests.rows['b'],'interrupted')
        self.assertEqual(limiter.released,1)

    async def test_no_answer_is_not_completed(self):
        requests=Requests(); limiter=Limiter(); execution=ChatExecution(requests,limiter,deadline=1,heartbeat_interval=1)
        async def operation(key): return {'status':'no_evidence'}
        result=await execution.run(1,'conv','c',{},operation)
        self.assertEqual(result['state']['status'],'failed')

    async def test_lost_heartbeat_and_user_cancellation_stop_work(self):
        for cancel in (False,True):
            requests=Requests(); limiter=Limiter(); limiter.fail_renew=not cancel
            execution=ChatExecution(requests,limiter,deadline=3,heartbeat_interval=1)
            started=asyncio.Event(); stopped=asyncio.Event()
            async def operation(key):
                started.set()
                try: await asyncio.sleep(10)
                finally: stopped.set()
            task=asyncio.create_task(execution.run(1,'conv','d',{},operation))
            await started.wait()
            if cancel: task.cancel()
            with self.assertRaises(asyncio.CancelledError if cancel else RuntimeError): await task
            self.assertTrue(stopped.is_set())
            self.assertEqual(requests.rows['d'],'cancelled' if cancel else 'failed')
            self.assertEqual(limiter.released,1)

    async def test_timeout_fences_before_slow_cancel_cleanup(self):
        requests=Requests(); limiter=Limiter(); execution=ChatExecution(requests,limiter,deadline=1,heartbeat_interval=1)
        observed=[]
        async def operation(key):
            try: await asyncio.sleep(10)
            except asyncio.CancelledError:
                try:
                    check_request(key)
                    requests.rows[key]='completed'
                except RuntimeError:
                    observed.append('guarded')
                raise
        with self.assertRaises(TimeoutError): await execution.run(1,'conv','e',{},operation)
        self.assertEqual(observed,['guarded'])
        self.assertEqual(requests.rows['e'],'interrupted')

    async def test_deadline_covers_slow_admission(self):
        requests=Requests(); limiter=Limiter(); execution=ChatExecution(requests,limiter,deadline=1,heartbeat_interval=1)
        started=asyncio.Event()
        async def slow_acquire(user,key): await asyncio.sleep(10)
        limiter.acquire=slow_acquire
        async def operation(key): started.set()
        with self.assertRaises(TimeoutError): await execution.run(1,'conv','f',{},operation)
        self.assertFalse(started.is_set())
        self.assertEqual(requests.rows['f'],'failed')

    async def test_inflight_commit_reports_authoritative_outcome(self):
        requests=Requests(); limiter=Limiter(); execution=ChatExecution(requests,limiter,deadline=1,heartbeat_interval=1)
        async def operation(key):
            begin_commit(key)
            try: await asyncio.sleep(10)
            except asyncio.CancelledError:
                requests.rows[key]='completed'  # Simulated committed transaction with lost acknowledgement.
                raise
        with self.assertRaises(OutcomeUnknown) as error:
            await execution.run(1,'conv','g',{},operation)
        self.assertEqual(error.exception.request_id,'g')
        self.assertEqual(error.exception.state['status'],'completed')
        self.assertEqual(requests.rows['g'],'completed')

    async def test_hung_release_does_not_block_request(self):
        requests=Requests(); limiter=Limiter(); done=asyncio.Event()
        async def hung_release(admission):
            try:
                await done.wait()
            except asyncio.CancelledError:
                await done.wait()
        limiter.release=hung_release
        execution=ChatExecution(requests,limiter,deadline=2,heartbeat_interval=1)
        async def operation(key):
            requests.rows[key]='completed'
            return {'status':'ok'}
        with patch('services.chat.execution._CLEANUP_TIMEOUT',0.05):
            result=await asyncio.wait_for(execution.run(1,'conv','i',{},operation),timeout=0.5)
        self.assertEqual(result['state']['status'],'completed')
        done.set()
        await asyncio.sleep(0)

    async def test_stopped_heartbeat_never_restarts_after_suppressed_cancel(self):
        requests=Requests(); limiter=Limiter(); entered=asyncio.Event(); unblock=asyncio.Event()
        async def renew(admission):
            limiter.renewed+=1
            if limiter.renewed==2:
                entered.set()
                try: await unblock.wait()
                except asyncio.CancelledError: await unblock.wait()
        async def failed_release(admission): raise ConnectionError('unavailable')
        limiter.renew=renew; limiter.release=failed_release
        execution=ChatExecution(requests,limiter,deadline=4,heartbeat_interval=1)
        async def operation(key):
            await entered.wait()
            requests.rows[key]='completed'
            return {'status':'ok'}
        with patch('services.chat.execution._CLEANUP_TIMEOUT',0.05):
            result=await execution.run(1,'conv','j',{},operation)
        self.assertEqual(result['state']['status'],'completed')
        unblock.set()
        await asyncio.sleep(1.1)
        self.assertEqual(limiter.renewed,2)

    async def test_cancellation_reaches_work_before_database_fence_returns(self):
        requests=Requests(); limiter=Limiter(); execution=ChatExecution(requests,limiter,deadline=1,heartbeat_interval=1)
        release=asyncio.Event(); stopped=asyncio.Event(); original=requests.read
        async def blocked_read(*args):
            await release.wait()
            return await original(*args)
        requests.read=blocked_read
        async def operation(key):
            try: await asyncio.sleep(10)
            finally: stopped.set()
        task=asyncio.create_task(execution.run(1,'conv','h',{},operation))
        await asyncio.wait_for(stopped.wait(),timeout=2)
        release.set()
        with self.assertRaises(TimeoutError): await task
        self.assertEqual(requests.rows['h'],'interrupted')

    async def test_admitted_post_commit_work_keeps_redis_lease(self):
        import asyncio
        from types import SimpleNamespace
        from unittest.mock import AsyncMock
        from services.chat.execution import ChatExecution
        from services.chat.requests import RequestConflict
        requests=SimpleNamespace(claim=AsyncMock(return_value={'id':'req'}),transition=AsyncMock(),
            heartbeat=AsyncMock(side_effect=RequestConflict('completed')),
            read=AsyncMock(return_value={'status':'completed','answer_version_id':'a'*32}))
        limiter=SimpleNamespace(lease_ms=300000,acquire=AsyncMock(return_value='lease'),
                                renew=AsyncMock(),release=AsyncMock())
        async def operation(request_id,admission):
            self.assertEqual(admission,'lease')
            await asyncio.sleep(1.1)
            return {'status':'complete'}
        result=await ChatExecution(requests,limiter,heartbeat_interval=1).run(1,'c','key',{},operation,with_admission=True)
        self.assertEqual(result['state']['status'],'completed')
        self.assertGreaterEqual(limiter.renew.await_count,2)
        self.assertEqual(requests.heartbeat.await_count,1)

    async def test_capability_expires_when_operation_finishes(self):
        from types import SimpleNamespace
        from unittest.mock import AsyncMock
        from services.chat.execution import ChatExecution
        captured=[]
        requests=SimpleNamespace(claim=AsyncMock(return_value={'id':'req'}),transition=AsyncMock(),
                                 read=AsyncMock(return_value={'status':'completed','answer_version_id':'a'*32}))
        limiter=SimpleNamespace(lease_ms=300000,acquire=AsyncMock(return_value='lease'),
                                renew=AsyncMock(),release=AsyncMock())
        async def operation(request_id,capability):
            captured.append(capability)
            return {'status':'complete'}
        await ChatExecution(requests,limiter).run(1,'c','key',{},operation,with_admission=True,with_capability=True)
        with self.assertRaises(PermissionError): await captured[0].verify()
