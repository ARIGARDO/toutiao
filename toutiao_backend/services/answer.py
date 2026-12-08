"""S04 internal entry point: trusted authenticated user to versioned evidence answer."""
import json
import re
from datetime import datetime
from zoneinfo import ZoneInfo
from pydantic import BaseModel, ConfigDict, Field
from models.users import User
from utils.auth import get_current_user
from services.conversations.store import ConversationStore
from services.memory import MemoryService
from services.rag.budget import ConservativeCounter, allocate_budget
from services.rag.context import ContextBuilder
from services.rag.evidence import EvidenceRegistry
from services.rag.generation import AnswerDraft, GenerationService, SYSTEM
from services.rag.reference import resolve_reference
from services.rag.followup import candidates, restore


class AnswerRequest(BaseModel):
    model_config=ConfigDict(extra='forbid',strict=True)
    question: str = Field(min_length=1,max_length=4096)
    news_id: int | None = Field(default=None,gt=0)
    category_id: int | None = Field(default=None,gt=0)
    rewrite: bool = False


class AnswerService:
    def __init__(self,sessions,manager,search,*,answer_manager=None):
        self.store=ConversationStore(sessions)
        self.memory=MemoryService(sessions,manager)
        self.manager=manager
        self.search=search
        self.generator=GenerationService(answer_manager or manager)
        self.counter=ConservativeCounter()

    async def _authenticate(self,authorization):
        if not isinstance(authorization,str) or not authorization.strip():
            raise PermissionError('authorization required')
        async with self.store.sessions() as session:
            principal=await get_current_user(authorization=authorization,db=session)
        if not isinstance(principal,User) or type(principal.id) is not int or principal.id<=0:
            raise PermissionError('authenticated principal required')
        return principal

    async def answer(self,authorization,conversation_id,request,*,now=None,request_id=None,on_delta=None,
                     effective_question=None,on_insufficient=None,task_plan=None,publication_scope=None):
        principal=await self._authenticate(authorization)
        request=AnswerRequest.model_validate(request)
        if not request.question.strip(): raise ValueError('blank question')
        now=now or datetime.now(ZoneInfo('Asia/Shanghai'))
        if not isinstance(now,datetime) or now.utcoffset() is None:
            raise ValueError('timezone-aware reference time required')
        scope=request.model_dump(exclude={'question'})
        scope['reference_time']=now.isoformat()
        turn=await self.store.begin_turn(principal.id,conversation_id,request.question,self.manager.settings,
                                         request_scope=scope)
        turn['effective_question'] = effective_question
        return await self._run(principal,conversation_id,request,turn,now=now,request_id=request_id,on_delta=on_delta,
                               on_insufficient=on_insufficient,task_plan=task_plan,publication_scope=publication_scope)

    async def regenerate(self,authorization,conversation_id,*,request_id=None,on_delta=None):
        principal=await self._authenticate(authorization)
        turn=await self.store.regeneration_state(principal.id,conversation_id)
        self.manager.settings.select(turn['model_id'])
        scope=dict(turn['request_scope'])
        try:
            reference=datetime.fromisoformat(scope.pop('reference_time'))
            if reference.utcoffset() is None: raise ValueError('naive reference')
            turn['resolution']=scope.pop('_resolved')
        except (KeyError,TypeError,ValueError):
            raise ValueError('original time reference or resolved scope is unavailable') from None
        request=AnswerRequest.model_validate({'question':turn['question'],**scope})
        return await self._run(principal,conversation_id,request,turn,now=reference,regenerate=True,request_id=request_id,on_delta=on_delta)

    async def _run(self,principal,conversation_id,request,turn,*,now=None,regenerate=False,request_id=None,on_delta=None,
                   on_insufficient=None,task_plan=None,publication_scope=None):
        if regenerate and turn['resolution'].get('publication_scope'):
            from services.rag.temporal import TimeConstraint
            saved_scope=turn['resolution']['publication_scope']
            publication_scope=TimeConstraint('publication', datetime.fromisoformat(saved_scope['start']),
                                             datetime.fromisoformat(saved_scope['end']), saved_scope['source'])
        spec=self.generator.manager.settings.select(turn['model_id'])
        capacity=spec.capabilities.context_window
        reserve=spec.max_output_tokens
        plan=allocate_budget(SYSTEM,request.question,counter=self.counter,model_capacity=capacity,
                             output_tokens=reserve,tool_schema=json.dumps(AnswerDraft.model_json_schema()))
        memory_args=({'exclude_from_sequence':turn['question_sequence'],
                      'expected_last_sequence':turn['answer_sequence']} if regenerate else
                     {'exclude_message_id':turn['message_id']})
        memory=await self.memory.prepare(principal.id,conversation_id,budget=plan.history_tokens,**memory_args)
        original_question = request.question
        effective_question = (turn['resolution'].get('effective_question', request.question) if regenerate
                              else turn.get('effective_question') or restore(request.question, memory.messages))
        if effective_question != request.question:
            request = request.model_copy(update={'question': effective_question})
        state=await self.store.state(principal.id,conversation_id)
        if state['revision']!=turn['revision'] or state['model_id']!=turn['model_id']:
            raise RuntimeError('conversation changed during preparation')
        if regenerate:
            if not isinstance(turn['resolution'],dict) or 'reference' not in turn['resolution']:
                raise ValueError('original reference resolution is unavailable')
            reference=turn['resolution']['reference']
            reference_status='reused' if reference else 'not_needed'
        elif request.news_id is not None:
            reference=None
            reference_status='not_needed'
        else:
            resolved=await resolve_reference(request.question,memory,self.manager,model_id=turn['model_id'])
            if resolved['status']=='clarification_required':
                return {'status':'clarification_required','reason':'unresolved_reference','answer':'','evidence':[]}
            reference=resolved['reference']
            reference_status=resolved['status']
        now=now or datetime.now(ZoneInfo('Asia/Shanghai'))
        scope_options={'publication_scope':publication_scope} if publication_scope is not None else {}
        result=await self.search.search(request.question,now=now,news_id=request.news_id,
            category_id=request.category_id,rewrite=request.rewrite,model_id=turn['model_id'],include_criteria=True,
            context_terms=reference,**scope_options)
        if result['status']!='ok':
            if not regenerate and result['status'] == 'out_of_coverage':
                latest=(result.get('coverage') or {}).get('end')
                try:
                    latest=datetime.fromisoformat(latest.replace('Z','+00:00')).astimezone(
                        ZoneInfo('Asia/Shanghai')).strftime('%Y年%m月%d日') if latest else None
                except (ValueError, AttributeError, TypeError):
                    latest=None
                period='“近期”按近7个自然日计算。' if result.get('time_source')=='default_recent_seven_days' else ''
                answer=period+'新闻索引未覆盖所询问的时间'+(f'，目前最晚至{latest}' if latest else '')+'。可以查询已有的历史新闻，或更新新闻数据与索引。'
                saved=await self.store.commit_answer(principal.id,conversation_id,turn,answer,[],request_id=request_id)
                return {'status':'out_of_coverage','answer':answer,'evidence':[],
                        'retrieval':{key:value for key,value in result.items() if key not in {'evidence','_criteria'}},**saved}
            if on_insufficient is not None and result['status'] in {'no_evidence', 'insufficient'}:
                upgraded = await on_insufficient(turn, memory, result)
                if upgraded is not None: return upgraded
            if not regenerate and result['status'] == 'clarification_required' and result.get('reason') == 'time_ambiguous':
                choices = candidates(request.question, memory.messages)
                if choices:
                    clarification = '请确认具体月份：' + '、'.join(choices) + '？'
                    saved = await self.store.commit_answer(principal.id, conversation_id, turn, clarification, [], request_id=request_id)
                    return {'status':'clarification_required','reason':'time_ambiguous','answer':clarification,
                            'candidates':choices,'evidence':[],**saved}
            return {'status':result['status'],'evidence':[],'answer':'',
                    'retrieval':{key:value for key,value in result.items() if key not in {'evidence','_criteria'}}}
        criteria=result['_criteria']
        resolution={'criteria':criteria.model_dump(mode='json') if criteria is not None else None,
                    'time_kind':result.get('time_kind'),'reference':reference}
        if publication_scope is not None:
            resolution['publication_scope']={'start':publication_scope.start.isoformat(),
                'end':publication_scope.end.isoformat(),'source':publication_scope.source}
        if regenerate and 'effective_question' in turn['resolution']:
            resolution['effective_question'] = effective_question
        elif not regenerate and effective_question != original_question:
            resolution['effective_question'] = effective_question
        if regenerate:
            if resolution!=turn['resolution']:
                return {'status':'scope_changed','answer':'','citations':[]}
        else:
            await self.store.record_resolution(principal.id,conversation_id,turn,resolution)
        indexer=self.search.retrieval.validator
        schema=self.counter.text(json.dumps(AnswerDraft.model_json_schema(),ensure_ascii=False))+64
        empty=json.dumps({'question':request.question,'evidence':[]},ensure_ascii=False)
        base_messages=[{'role':'system','content':SYSTEM},*self.memory.as_messages(memory.summary,memory.messages),
                       {'role':'user','content':empty}]
        remaining=plan.effective_limit-self.counter.messages(base_messages).tokens-schema-reserve-512
        if remaining<=0:
            return {'status':'insufficient_budget','answer':'','evidence':[]}
        try:
            spans=await ContextBuilder(indexer).build(result['evidence'],criteria=criteria,budget=remaining)
            registry=await EvidenceRegistry.register(indexer,spans,criteria=criteria,budget=remaining)
        except Exception:
            return {'status':'service_error','reason':'evidence_unavailable','answer':'','evidence':[]}
        if not registry.items:
            return {'status':'insufficient','answer':'','evidence':[]}
        try:
            options={'on_delta':on_delta} if on_delta is not None else {}
            generated=await self.generator.answer(request.question,registry,memory=memory,model_id=turn['model_id'],**options)
        except ValueError:
            return {'status':'insufficient_budget','answer':'','evidence':[]}
        if generated['status'] not in {'complete','partial'}:
            if on_insufficient is not None and generated['status'] == 'insufficient':
                upgraded = await on_insufficient(turn, memory, {**generated, 'evidence':result['evidence']})
                if upgraded is not None: return upgraded
            return generated
        if criteria is not None and re.search(r'新闻|报道', request.question) and re.search(r'介绍|汇总|梳理|概述|有哪些|什么', request.question):
            count = len({item.news_id for item in generated.get('citations', [])})
            if count:
                generated['answer'] += f'\n\n说明：以上仅介绍检索并引用的 {count} 条新闻，不代表所选时间范围内的全部新闻。'
        # Do not persist or return an answer if source/alias changed during the model call.
        try:
            fresh=await EvidenceRegistry.register(indexer,spans,criteria=criteria,budget=remaining)
        except Exception:
            return {'status':'service_error','reason':'evidence_unavailable','answer':'','citations':[]}
        if fresh.items!=registry.items:
            return {'status':'stale_evidence','answer':'','citations':[]}
        task_state = None
        if task_plan is not None and task_plan.pending:
            task_state = {'question':task_plan.question, 'objectives':task_plan.objectives,
                          'pending':task_plan.pending, 'clarification':task_plan.clarification}
            if task_plan.clarification and task_plan.clarification not in generated['answer']:
                generated['answer'] += '\n\n' + task_plan.clarification
            generated['status'] = 'partial'
        trace=[{'tool':'search_news','status':'ok','summary':f"检索到 {len(result.get('evidence') or [])} 条证据"}]
        if regenerate:
            version_id=await self.store.regenerate(principal.id,conversation_id,turn['message_id'],
                generated['answer'],expected_revision=turn['revision'],expected_model=turn['model_id'],
                citations=generated['citations'],request_id=request_id,trace=trace)
            saved={'message_id':turn['message_id'],'answer_version_id':version_id}
        else:
            saved=await self.store.commit_answer(principal.id,conversation_id,turn,
                                                 generated['answer'],generated['citations'],request_id=request_id,
                                                 trace=trace, task_state=task_state)
        generated.update(saved, memory_status=memory.status,
                         reference_status=reference_status,retrieval_count=result.get('retrieval_count'))
        return generated
