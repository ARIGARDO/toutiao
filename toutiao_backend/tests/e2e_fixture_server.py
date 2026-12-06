"""Disposable MySQL/Redis integration server; controlled answer, real API/state.

Start only against an explicitly provisioned database named s05_browser_*.
Never point this server at a business database.
"""
import asyncio
import os
import re
from uuid import uuid4
from contextlib import asynccontextmanager
from types import SimpleNamespace

if not re.fullmatch(r's05_browser_[a-z0-9_]+',os.getenv('DB_NAME','')):
    raise RuntimeError('DB_NAME must be an isolated s05_browser_* schema')

from fastapi import FastAPI,Depends
from fastapi.middleware.cors import CORSMiddleware
from config.db_conf import AsyncSessionLocal,async_engine
from config.cache_conf import redis_client
from models.users import Base
from models.conversation import Conversation,ChatMessage,AnswerVersion,ConversationSummary,CitationSnapshot
from models.chat_request import ChatRequestState
from models.users import User
from sqlalchemy import select
from routers.users import router as users_router
from routers.ai_v1 import router as ai_router
from services.chat.runtime import runtime
from services.chat.execution import ChatExecution
from services.chat.limits import ChatLimiter
from services.chat.requests import RequestStore
from services.conversations.store import ConversationStore
from services.rag.evidence import Evidence
from utils.auth import get_current_user
from scripts.init_conversations import ensure_schema

class ControlledAnswer:
    async def answer(self,authorization,conversation_id,request,*,request_id,on_delta):
        async with AsyncSessionLocal() as session:
            user=await get_current_user(authorization=authorization,db=session)
        store=ConversationStore(AsyncSessionLocal)
        settings=SimpleNamespace(select=lambda _:None)
        turn=await store.begin_turn(user.id,conversation_id,request['question'],settings,request_scope={})
        malicious='<img src=x onerror="window.s05FixtureXss=1">'
        text=malicious if request['question']=='恶意测试' else '人工测试回答 [E1]'
        citations=[] if request['question']=='恶意测试' else [Evidence(
            'E1',1,'人工测试标题',None,'人工正文',0,4,((0,1),(1,2),(2,3),(3,4)),
            'a'*64,('fixture-point',),'/news/detail/1')]
        await on_delta(malicious if request['question']=='恶意测试' else '人工测试增量')
        if request['question']=='故障测试': raise RuntimeError('synthetic-stream-failure')
        if request['question']=='取消测试': await asyncio.sleep(30)
        saved=await store.commit_answer(user.id,conversation_id,turn,text,citations,request_id=request_id)
        return {'status':'complete','answer':text,'citations':citations,**saved}

    async def regenerate(self,authorization,conversation_id,*,request_id,on_delta):
        async with AsyncSessionLocal() as session:
            user=await get_current_user(authorization=authorization,db=session)
        store=ConversationStore(AsyncSessionLocal)
        turn=await store.regeneration_state(user.id,conversation_id)
        await on_delta('人工重新生成增量')
        version=await store.regenerate(user.id,conversation_id,turn['message_id'],'人工重新生成答案',
            expected_revision=turn['revision'],expected_model=turn['model_id'],citations=[],request_id=request_id)
        return {'status':'complete','answer':'人工重新生成答案','citations':[],
                'message_id':turn['message_id'],'answer_version_id':version}

@asynccontextmanager
async def lifespan(app):
    namespace='s05:browser:'+uuid4().hex
    async with async_engine.begin() as conn:
        await ensure_schema(conn)
    async def get():
        return ChatExecution(RequestStore(AsyncSessionLocal),ChatLimiter(redis_client,namespace=namespace)),ControlledAnswer()
    runtime.get=get
    try:
        yield
    finally:
        async for key in redis_client.scan_iter(match=namespace+':*'):
            await redis_client.delete(key)
        await redis_client.aclose()
        await async_engine.dispose()

app=FastAPI(lifespan=lifespan)
app.add_middleware(CORSMiddleware,allow_origins=['http://127.0.0.1:5173'],allow_methods=['*'],allow_headers=['*'])
app.include_router(users_router)
app.include_router(ai_router)

@app.get('/fixture/requests')
async def fixture_requests(user:User=Depends(get_current_user)):
    async with AsyncSessionLocal() as session:
        rows=(await session.execute(select(ChatRequestState).where(ChatRequestState.user_id==user.id)
                                    .order_by(ChatRequestState.created_at,ChatRequestState.id))).scalars().all()
        return [{'id':row.id,'status':row.status,'answer_version_id':row.answer_version_id} for row in rows]

@app.get('/fixture/versions/{conversation_id}')
async def fixture_versions(conversation_id:str,user:User=Depends(get_current_user)):
    async with AsyncSessionLocal() as session:
        await ConversationStore(AsyncSessionLocal)._owned(session,user.id,conversation_id)
        rows=(await session.execute(select(AnswerVersion).join(ChatMessage,AnswerVersion.message_id==ChatMessage.id)
            .where(ChatMessage.conversation_id==conversation_id).order_by(AnswerVersion.version))).scalars().all()
        return [{'id':row.id,'message_id':row.message_id,'version':row.version} for row in rows]
