"""Opt-in namespaced Redis admission tests; never flushes shared Redis."""
import asyncio
import os
import unittest
from uuid import uuid4
from unittest.mock import AsyncMock
import redis.asyncio as redis
from services.chat.limits import ChatLimiter, AdmissionRejected


class ValidationTests(unittest.IsolatedAsyncioTestCase):
    async def test_invalid_inputs_and_closed_failure(self):
        service=ChatLimiter(AsyncMock(eval=AsyncMock(side_effect=ConnectionError())))
        for user,key in [(0,'a'*16),(True,'a'*16),(1,'short')]:
            with self.assertRaises(ValueError): await service.acquire(user,key)
        with self.assertRaises(AdmissionRejected) as error:
            await service.acquire(1,'a'*16)
        self.assertEqual(error.exception.code,'limiter_unavailable')


@unittest.skipUnless(os.getenv('S05_REDIS_TESTS')=='1','isolated Redis namespace required')
class RedisTests(unittest.IsolatedAsyncioTestCase):
    async def test_concurrency_rate_idempotency_and_release(self):
        client=redis.Redis(host='127.0.0.1',port=6379,decode_responses=True)
        namespace='s05test:'+uuid4().hex
        limiter=ChatLimiter(client,rate=2,global_limit=2,namespace=namespace)
        try:
            acquired=await limiter.acquire(1,'a'*16)
            await limiter.renew(acquired)
            with self.assertRaises(AdmissionRejected) as error:
                await limiter.acquire(1,'a'*16)
            self.assertEqual(error.exception.code,'duplicate')
            with self.assertRaises(AdmissionRejected) as error:
                await limiter.acquire(1,'b'*16)
            self.assertEqual(error.exception.code,'user_busy')
            second=await limiter.acquire(2,'c'*16)
            with self.assertRaises(AdmissionRejected) as error:
                await limiter.acquire(3,'d'*16)
            self.assertEqual(error.exception.code,'global_busy')
            await limiter.release(acquired)
            with self.assertRaises(AdmissionRejected) as error:
                await limiter.renew(acquired)
            self.assertEqual(error.exception.code,'lease_lost')
            third=await limiter.acquire(1,'b'*16)
            await limiter.release(third)
            with self.assertRaises(AdmissionRejected) as error:
                await limiter.acquire(1,'e'*16)
            self.assertEqual(error.exception.code,'rate_limited')
            await limiter.release(second)
            results=await asyncio.gather(*(limiter.acquire(4,str(i)*16) for i in range(2)),return_exceptions=True)
            self.assertEqual(sum(not isinstance(x,Exception) for x in results),1)
            self.assertEqual(sum(isinstance(x,AdmissionRejected) and x.code=='user_busy' for x in results),1)
            for value in results:
                if not isinstance(value,Exception): await limiter.release(value)
            stale=await limiter.acquire(5,'p'*16)
            await client.delete(stale.user_key)  # Simulate loss of this lease only.
            fresh=await limiter.acquire(5,'q'*16)
            with self.assertRaises(AdmissionRejected): await limiter.renew(stale)
            await limiter.release(stale)
            self.assertEqual(await client.get(fresh.user_key),fresh.token)
            await limiter.release(fresh)
            longer=ChatLimiter(client,lease_ms=400000,namespace=namespace)
            shorter=ChatLimiter(client,lease_ms=180000,namespace=namespace)
            long_slot=await longer.acquire(10,'l'*16)
            short_slot=await shorter.acquire(11,'s'*16)
            self.assertGreater(await client.pttl(namespace+':global'),390000)
            await longer.release(long_slot)
            await shorter.release(short_slot)
        finally:
            async for key in client.scan_iter(match=namespace+':*'):
                await client.delete(key)
            await client.aclose()
