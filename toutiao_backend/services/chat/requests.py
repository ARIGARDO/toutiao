"""Durable idempotency and owner-scoped request terminal transitions."""
import hashlib
import json
import re
from datetime import timedelta
from sqlalchemy import select, func
from sqlalchemy.exc import IntegrityError
from models.chat_request import ChatRequestState
from services.conversations.store import ConversationStore


class RequestConflict(RuntimeError):
    pass


class RequestStore:
    def __init__(self,sessions):
        self.sessions=sessions
        self.conversations=ConversationStore(sessions)

    async def claim(self,user_id,conversation_id,key,payload):
        if not isinstance(key,str) or not re.fullmatch(r'[A-Za-z0-9._-]{16,128}',key):
            raise ValueError('invalid idempotency key')
        digest=hashlib.sha256(key.encode()).hexdigest()
        if not isinstance(payload,dict): raise ValueError('request payload must be an object')
        try:
            encoded=json.dumps(payload,sort_keys=True,ensure_ascii=False,separators=(',',':'),allow_nan=False).encode('utf-8')
        except (TypeError,ValueError):
            raise ValueError('invalid request payload') from None
        if len(encoded)>65536: raise ValueError('request payload too large')
        request_digest=hashlib.sha256(encoded).hexdigest()
        try:
            async with self.sessions.begin() as session:
                await self.conversations._owned(session,user_id,conversation_id,lock=True)
                now=await session.scalar(select(func.utc_timestamp()))
                row=ChatRequestState(user_id=user_id,conversation_id=conversation_id,key_digest=digest,
                                     request_digest=request_digest,status='pending',created_at=now,updated_at=now)
                session.add(row); await session.flush()
                return {'id':row.id,'status':row.status}
        except IntegrityError:
            # Never re-run an existing key; callers can inspect the terminal state.
            async with self.sessions() as session:
                await self.conversations._owned(session,user_id,conversation_id)
                row=(await session.execute(select(ChatRequestState).where(
                    ChatRequestState.user_id==user_id,ChatRequestState.key_digest==digest))).scalar_one_or_none()
                if row is None: raise
                if row.conversation_id!=conversation_id: raise RequestConflict('key belongs to another conversation')
                if row.request_digest!=request_digest: raise RequestConflict('key belongs to another request')
                request_id=row.id
            current=await self.read(user_id,request_id)
            current['duplicate']=True
            return current

    async def transition(self,user_id,request_id,expected,new_status):
        if expected not in {'pending','generating'} or new_status not in {'generating','cancelled','interrupted','failed'}:
            raise ValueError('invalid transition')
        if (expected,new_status) not in {('pending','generating'),('pending','cancelled'),('pending','failed'),
                                         ('generating','cancelled'),
                                         ('generating','interrupted'),('generating','failed')}:
            raise ValueError('invalid transition')
        async with self.sessions.begin() as session:
            row=(await session.execute(select(ChatRequestState).where(ChatRequestState.id==request_id,
                ChatRequestState.user_id==user_id).with_for_update())).scalar_one_or_none()
            if row is None: raise LookupError('request not found')
            if row.status!=expected: raise RequestConflict('request state changed')
            row.status=new_status
            row.updated_at=await session.scalar(select(func.utc_timestamp()))

    async def heartbeat(self,user_id,request_id):
        async with self.sessions.begin() as session:
            row=(await session.execute(select(ChatRequestState).where(ChatRequestState.id==request_id,
                ChatRequestState.user_id==user_id).with_for_update())).scalar_one_or_none()
            if row is None: raise LookupError('request not found')
            if row.status!='generating': raise RequestConflict('request state changed')
            row.updated_at=await session.scalar(select(func.utc_timestamp()))

    async def append_partial(self,user_id,request_id,text):
        """Store untrusted in-progress text, never a completed answer or citation."""
        if not isinstance(text,str) or not text:
            raise ValueError('nonempty partial text required')
        async with self.sessions.begin() as session:
            row=(await session.execute(select(ChatRequestState).where(ChatRequestState.id==request_id,
                ChatRequestState.user_id==user_id).with_for_update())).scalar_one_or_none()
            if row is None: raise LookupError('request not found')
            if row.status!='generating': raise RequestConflict('request state changed')
            combined=(row.partial_text or '')+text
            if len(combined)>30000 or len(combined.encode('utf-8'))>60000:
                raise ValueError('partial text exceeds storage limit')
            row.partial_text=combined
            row.updated_at=await session.scalar(select(func.utc_timestamp()))

    async def finish_without_answer(self,user_id,request_id,code):
        allowed={'no_evidence','insufficient','out_of_coverage','clarification_required',
                 'permission_denied','service_error','stale_evidence','scope_changed',
                 'insufficient_budget','non_news'}
        if code not in allowed: raise ValueError('invalid result code')
        async with self.sessions.begin() as session:
            row=(await session.execute(select(ChatRequestState).where(ChatRequestState.id==request_id,
                ChatRequestState.user_id==user_id).with_for_update())).scalar_one_or_none()
            if row is None: raise LookupError('request not found')
            if row.status!='generating': raise RequestConflict('request state changed')
            row.status='failed'; row.result_code=code
            row.updated_at=await session.scalar(select(func.utc_timestamp()))

    async def read(self,user_id,request_id,*,stale_seconds=300):
        if type(stale_seconds) is not int or stale_seconds<300:
            raise ValueError('invalid recovery threshold')
        async with self.sessions.begin() as session:
            row=(await session.execute(select(ChatRequestState).where(ChatRequestState.id==request_id,
                ChatRequestState.user_id==user_id).with_for_update())).scalar_one_or_none()
            if row is None: raise LookupError('request not found')
            cutoff=(await session.scalar(select(func.utc_timestamp())))-timedelta(seconds=stale_seconds)
            if row.status in {'pending','generating'} and row.updated_at<cutoff:
                row.status='interrupted'
            status='completed_unlinked' if row.status=='completed' and not row.answer_version_id else row.status
            return {'id':row.id,'conversation_id':row.conversation_id,'status':status,
                    'answer_version_id':row.answer_version_id,'result_code':row.result_code,
                    'partial_text':row.partial_text if status in {'cancelled','interrupted','failed'} else None,
                    'partial_text_unverified':bool(row.partial_text and status in {'cancelled','interrupted','failed'})}
