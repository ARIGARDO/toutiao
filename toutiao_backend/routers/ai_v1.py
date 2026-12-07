"""S05 authenticated AI model and conversation management endpoints."""
import asyncio
import re
from fastapi import APIRouter, Depends, Header, HTTPException, Response
from fastapi.responses import StreamingResponse
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import select
from config.db_conf import AsyncSessionLocal,get_db
from config.llm_conf import load_model_settings, ModelConfigError
from models.conversation import Conversation
from models.users import User
from services.conversations.store import ConversationStore
from services.chat.requests import RequestStore
from services.chat.runtime import runtime
from services.chat.streaming import frame, stream_agent_answer, stream_answer
from services.news_interpret import stream_interpret
from services.chat.limits import AdmissionRejected
from services.answer import AnswerRequest
from utils.auth import get_current_user

router=APIRouter(prefix='/api/v1/ai',tags=['ai-v1'])


async def ai_user(authorization: str | None=Header(default=None,alias='Authorization'),db=Depends(get_db,scope='function')):
    if not authorization or not authorization.strip():
        raise HTTPException(401,'需要登录')
    return await get_current_user(authorization=authorization,db=db)


@router.on_event('shutdown')
async def close_ai_runtime():
    await runtime.close()


async def _stream_agent(conversation_id,user,authorization,key,payload,regenerate):
    if not key or not re.fullmatch(r'[A-Za-z0-9._-]{16,128}',key):
        raise HTTPException(422,'无效的幂等键')
    try:
        execution,_=await runtime.get()
        agent=await runtime.get_agent()
    except Exception:
        raise HTTPException(503,'AI 服务不可用') from None
    events=stream_agent_answer(execution,agent,user_id=user.id,authorization=authorization,
                               conversation_id=conversation_id,key=key,payload=payload,regenerate=regenerate)
    return StreamingResponse(events,media_type='text/event-stream',
                             headers={'Cache-Control':'no-cache, no-transform','X-Accel-Buffering':'no'})


async def _stream(conversation_id,user,authorization,key,payload,regenerate):
    if not key or not re.fullmatch(r'[A-Za-z0-9._-]{16,128}',key):
        raise HTTPException(422,'无效的幂等键')
    try:
        execution,service=await runtime.get()
    except Exception:
        raise HTTPException(503,'AI 服务不可用') from None
    events=stream_answer(execution,service,user_id=user.id,authorization=authorization,
                         conversation_id=conversation_id,key=key,payload=payload,regenerate=regenerate)
    return StreamingResponse(events,media_type='text/event-stream',
                             headers={'Cache-Control':'no-cache, no-transform','X-Accel-Buffering':'no'})


class ChatRequest(BaseModel):
    model_config=ConfigDict(extra='forbid',strict=True)
    question: str=Field(min_length=1,max_length=4096)
    news_id: int|None=Field(default=None,gt=0)
    category_id: int|None=Field(default=None,gt=0)
    mode: str=Field(default='rag',pattern=r'^(auto|rag|agent)$')
    rewrite: bool=False


@router.post('/conversations/{conversation_id}/stream')
async def stream_new_answer(conversation_id:str,body:ChatRequest,user:User=Depends(ai_user),
                            authorization:str=Header(alias='Authorization'),
                            key:str=Header(alias='Idempotency-Key')):
    if not body.question.strip(): raise HTTPException(422,'问题不能为空')
    force_route=None
    use_agent=body.mode!='rag'
    if body.mode=='auto':
        try:
            agent=await runtime.get_agent()
            context=None
            try:
                snapshot=await agent.memory.snapshot(user.id,conversation_id)
                recent=[m for m in snapshot['messages'][-4:] if m['role'] in {'user','assistant'}]
                context='\n'.join(('%s: %s' % (m['role'],m['content'][:300])) for m in recent)
            except Exception:
                context=None
            decision=await agent.router.decide(body.question,news_id=body.news_id,
                                               category_id=body.category_id,mode='auto',context=context)
        except Exception:
            raise HTTPException(503,'AI 服务不可用') from None
        use_agent=decision.route in {'agent','stats'}
        force_route=decision.route if use_agent else 'rag'
    elif body.mode=='agent':
        force_route='agent'
    if use_agent:
        payload={'request':body.model_dump(),'force_route':force_route}
        return await _stream_agent(conversation_id,user,authorization,key,payload,False)
    payload={'request':body.model_dump(exclude={'mode'}),'force_route':None}
    return await _stream(conversation_id,user,authorization,key,payload,False)


@router.post('/conversations/{conversation_id}/regenerate/stream')
async def stream_regenerate(conversation_id:str,user:User=Depends(ai_user),
                            authorization:str=Header(alias='Authorization'),
                            key:str=Header(alias='Idempotency-Key')):
    try:
        state=await ConversationStore(AsyncSessionLocal).regeneration_state(user.id,conversation_id)
    except (LookupError,ValueError):
        raise HTTPException(404,'最近回答不可用') from None
    stored_mode=(state.get('request_scope') or {}).get('mode','rag')
    if stored_mode in {'auto','agent'}:
        return await _stream_agent(conversation_id,user,authorization,key,{'regenerate':True},True)
    return await _stream(conversation_id,user,authorization,key,{'regenerate':True},True)


@router.post('/news/{news_id}/interpret/stream')
async def interpret_news(news_id:int,user:User=Depends(ai_user),
                         authorization:str=Header(alias='Authorization'),
                         key:str=Header(alias='Idempotency-Key')):
    if type(news_id) is not int or news_id<=0:
        raise HTTPException(422,'无效的新闻ID')
    if not key or not re.fullmatch(r'[A-Za-z0-9._-]{16,128}',key):
        raise HTTPException(422,'无效的幂等键')
    try:
        execution,_=await runtime.get()
        agent=await runtime.get_agent()
    except Exception:
        raise HTTPException(503,'AI 服务不可用') from None
    limiter=execution.limiter
    try:
        admission=await limiter.acquire(user.id,key)
    except AdmissionRejected as error:
        raise HTTPException(429,'请求过于频繁，请稍后重试') from None
    manager=runtime.answer_manager

    async def events():
        yield frame('start',{'provisional':False})
        yield frame('status',{'state':'generating'})
        try:
            async for text in stream_interpret(manager=manager,source=agent.source,news_id=news_id):
                yield frame('delta',{'text':text,'provisional':False})
            yield frame('done',{'status':'complete','news_id':news_id})
        except asyncio.CancelledError:
            raise
        except LookupError:
            yield frame('error',{'code':'not_found'})
        except Exception:
            yield frame('error',{'code':'service_error'})
        finally:
            await limiter.release(admission)
    return StreamingResponse(events(),media_type='text/event-stream',
                             headers={'Cache-Control':'no-cache, no-transform','X-Accel-Buffering':'no'})


@router.get('/requests/{request_id}')
async def read_request(request_id:str,user:User=Depends(ai_user)):
    try:
        return await RequestStore(AsyncSessionLocal).read(user.id,request_id)
    except LookupError:
        raise HTTPException(404,'请求不存在') from None


class CreateConversation(BaseModel):
    model_config=ConfigDict(extra='forbid',strict=True)
    title: str=Field(min_length=1,max_length=200)
    model_id: str=Field(min_length=1,max_length=80)


class RenameConversation(BaseModel):
    model_config=ConfigDict(extra='forbid',strict=True)
    title: str=Field(min_length=1,max_length=200)


def verified_model(settings,model_id):
    """Expose only the S01/S04 validated Agnes integration."""
    try:
        selected=settings.select(model_id)
    except ModelConfigError:
        raise HTTPException(400,'无效模型') from None
    if (selected.id!=model_id or selected.id!='agnes-flash' or selected.model!='agnes-3.0-flash'
            or not selected.capabilities.streaming or not selected.capabilities.structured_output
            or not selected.capabilities.structured_method):
        raise HTTPException(400,'模型尚未完成验证')
    return selected


@router.get('/models')
async def models_list(user: User=Depends(ai_user)):
    try:
        settings=load_model_settings()
        selected=verified_model(settings,'agnes-flash')
    except ModelConfigError:
        raise HTTPException(503,'模型配置不可用') from None
    except HTTPException:
        return {'models':[]}
    return {'models':[{'id':selected.id,'label':selected.label,'context_capacity':'declared',
                       'token_counter':selected.capabilities.token_counter}]}


@router.post('/conversations',status_code=201)
async def create_conversation(body:CreateConversation,user:User=Depends(ai_user)):
    try:
        settings=load_model_settings()
    except ModelConfigError:
        raise HTTPException(503,'模型配置不可用') from None
    verified_model(settings,body.model_id)
    try:
        identifier=await ConversationStore(AsyncSessionLocal).create(user.id,body.title,body.model_id)
    except ValueError:
        raise HTTPException(422,'会话标题无效') from None
    return {'id':identifier}


@router.get('/conversations')
async def list_conversations(user:User=Depends(ai_user)):
    try:
        await ConversationStore(AsyncSessionLocal).backfill_default_titles(user.id)
    except Exception:
        pass
    async with AsyncSessionLocal() as session:
        rows=(await session.execute(select(Conversation).where(Conversation.user_id==user.id)
              .order_by(Conversation.created_at.desc(),Conversation.id.desc()).limit(100))).scalars().all()
        return {'conversations':[{'id':r.id,'title':r.title,'model_id':r.model_id,
                                   'created_at':r.created_at.isoformat()+'Z'} for r in rows]}


@router.delete('/conversations')
async def clear_conversations(user:User=Depends(ai_user)):
    store=ConversationStore(AsyncSessionLocal)
    try:
        if await store.active_requests(user.id):
            raise HTTPException(409,'有正在生成的回答，请先停止后再清空历史')
        deleted=await store.clear_all(user.id)
    except HTTPException:
        raise
    except Exception:
        raise HTTPException(500,'清空历史失败，请稍后重试') from None
    return {'deleted':deleted}


@router.get('/conversations/{conversation_id}')
async def read_conversation(conversation_id:str,user:User=Depends(ai_user)):
    try:
        history=await ConversationStore(AsyncSessionLocal).history(user.id,conversation_id,detailed=True)
    except (LookupError,ValueError):
        raise HTTPException(404,'会话不存在') from None
    return {'messages':history}


@router.patch('/conversations/{conversation_id}')
async def rename_conversation(conversation_id:str,body:RenameConversation,user:User=Depends(ai_user)):
    try:
        await ConversationStore(AsyncSessionLocal).rename(user.id,conversation_id,body.title)
    except LookupError:
        raise HTTPException(404,'会话不存在') from None
    except ValueError:
        raise HTTPException(422,'输入无效') from None
    return {'ok':True}


@router.delete('/conversations/{conversation_id}',status_code=204)
async def delete_conversation(conversation_id:str,user:User=Depends(ai_user)):
    try:
        await ConversationStore(AsyncSessionLocal).remove(user.id,conversation_id)
    except (LookupError,ValueError):
        raise HTTPException(404,'会话不存在') from None
    return Response(status_code=204)
