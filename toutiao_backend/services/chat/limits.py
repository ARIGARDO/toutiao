"""Redis-backed atomic admission for AI calls; ordinary news is independent."""
import hashlib
import re
from dataclasses import dataclass
from uuid import uuid4


ACQUIRE = r'''
local now = redis.call('TIME')
local ms = now[1] * 1000 + math.floor(now[2] / 1000)
redis.call('ZREMRANGEBYSCORE', KEYS[1], '-inf', ms - 60000)
redis.call('ZREMRANGEBYSCORE', KEYS[3], '-inf', ms)
if redis.call('EXISTS', KEYS[4]) == 1 then return 'duplicate' end
if redis.call('ZCARD', KEYS[1]) >= tonumber(ARGV[2]) then return 'rate_limited' end
if redis.call('EXISTS', KEYS[2]) == 1 then return 'user_busy' end
if redis.call('ZCARD', KEYS[3]) >= tonumber(ARGV[3]) then return 'global_busy' end
redis.call('ZADD', KEYS[1], ms, ARGV[1]); redis.call('PEXPIRE', KEYS[1], 61000)
redis.call('SET', KEYS[2], ARGV[1], 'PX', ARGV[4])
redis.call('ZADD', KEYS[3], ms + tonumber(ARGV[4]), ARGV[1])
local latest = redis.call('ZRANGE', KEYS[3], -1, -1, 'WITHSCORES')
redis.call('PEXPIRE', KEYS[3], math.max(1, math.ceil(tonumber(latest[2]) - ms)))
redis.call('SET', KEYS[4], 'accepted', 'PX', ARGV[5])
return 'accepted'
'''

RELEASE = r'''
if redis.call('GET', KEYS[1]) == ARGV[1] then redis.call('DEL', KEYS[1]) end
redis.call('ZREM', KEYS[2], ARGV[1])
return 1
'''

RENEW = r'''
local now = redis.call('TIME')
local ms = now[1] * 1000 + math.floor(now[2] / 1000)
local score = redis.call('ZSCORE', KEYS[2], ARGV[1])
if redis.call('GET', KEYS[1]) ~= ARGV[1] or not score or tonumber(score) <= ms then return 0 end
redis.call('PEXPIRE', KEYS[1], ARGV[2])
redis.call('ZADD', KEYS[2], ms + tonumber(ARGV[2]), ARGV[1])
local latest = redis.call('ZRANGE', KEYS[2], -1, -1, 'WITHSCORES')
redis.call('PEXPIRE', KEYS[2], math.max(1, math.ceil(tonumber(latest[2]) - ms)))
return 1
'''


@dataclass(frozen=True)
class Admission:
    token: str
    user_key: str


class AdmissionRejected(RuntimeError):
    def __init__(self, code):
        self.code=code
        super().__init__(code)


class ChatLimiter:
    def __init__(self, redis, *, rate=10, global_limit=2, lease_ms=300000, idempotency_ms=86400000,
                 namespace='ai:admission'):
        if any(type(x) is not int or x<=0 for x in (rate,global_limit,lease_ms,idempotency_ms)):
            raise ValueError('invalid limiter configuration')
        if lease_ms < 180000 or idempotency_ms < lease_ms:
            raise ValueError('lease must cover request deadline and idempotency must outlast lease')
        if not isinstance(namespace,str) or not re.fullmatch(r'[a-z0-9:_-]{1,80}',namespace):
            raise ValueError('invalid namespace')
        self.redis=redis; self.rate=rate; self.global_limit=global_limit
        self.lease_ms=lease_ms; self.idempotency_ms=idempotency_ms; self.namespace=namespace

    async def acquire(self,user_id,idempotency_key):
        if type(user_id) is not int or user_id<=0:
            raise ValueError('invalid user')
        if not isinstance(idempotency_key,str) or not re.fullmatch(r'[A-Za-z0-9._-]{16,128}',idempotency_key):
            raise ValueError('invalid idempotency key')
        digest=hashlib.sha256(f'{user_id}:{idempotency_key}'.encode()).hexdigest()
        user_key=f'{self.namespace}:user:{user_id}'
        token=uuid4().hex
        try:
            result=await self.redis.eval(ACQUIRE,4,f'{self.namespace}:rate:{user_id}',user_key,
                f'{self.namespace}:global',f'{self.namespace}:request:{digest}',token,self.rate,
                self.global_limit,self.lease_ms,self.idempotency_ms)
        except Exception:
            raise AdmissionRejected('limiter_unavailable') from None
        if isinstance(result,bytes): result=result.decode('ascii')
        if result!='accepted': raise AdmissionRejected(result)
        return Admission(token,user_key)

    async def release(self,admission):
        try:
            await self.redis.eval(RELEASE,2,admission.user_key,f'{self.namespace}:global',admission.token)
        except Exception:
            # Expiring leases prevent permanent resource leaks when Redis fails.
            raise AdmissionRejected('limiter_unavailable') from None

    async def renew(self,admission):
        try:
            renewed=await self.redis.eval(RENEW,2,admission.user_key,f'{self.namespace}:global',
                                          admission.token,self.lease_ms)
        except Exception:
            raise AdmissionRejected('limiter_unavailable') from None
        if renewed!=1:
            raise AdmissionRejected('lease_lost')
