"""S04 internal entry point: trusted authenticated user to versioned evidence answer."""
import json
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

    async def answer(self,authorization,conversation_id,request,*,now=None):
        if not isinstance(authorization,str) or not authorization.strip():
            raise PermissionError('authorization required')
        async with self.store.sessions() as session:
            principal=await get_current_user(authorization=authorization,db=session)
        if not isinstance(principal,User) or type(principal.id) is not int or principal.id<=0:
            raise PermissionError('authenticated principal required')
        request=AnswerRequest.model_validate(request)
        if not request.question.strip(): raise ValueError('blank question')
        turn=await self.store.begin_turn(principal.id,conversation_id,request.question,self.manager.settings)
        spec=self.generator.manager.settings.select(turn['model_id'])
        capacity=spec.capabilities.context_window
        reserve=max(2048,spec.max_output_tokens)
        plan=allocate_budget(SYSTEM,request.question,counter=self.counter,model_capacity=capacity,
                             output_tokens=reserve,tool_schema=json.dumps(AnswerDraft.model_json_schema()))
        memory=await self.memory.prepare(principal.id,conversation_id,budget=plan.history_tokens,
                                         exclude_message_id=turn['message_id'])
        state=await self.store.state(principal.id,conversation_id)
        if state['revision']!=turn['revision'] or state['model_id']!=turn['model_id']:
            raise RuntimeError('conversation changed during preparation')
        now=now or datetime.now(ZoneInfo('Asia/Shanghai'))
        result=await self.search.search(request.question,now=now,news_id=request.news_id,
            category_id=request.category_id,rewrite=request.rewrite,model_id=turn['model_id'],include_criteria=True)
        if result['status']!='ok':
            return {'status':result['status'],'evidence':[],'answer':'',
                    'retrieval':{key:value for key,value in result.items() if key not in {'evidence','_criteria'}}}
        criteria=result['_criteria']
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
            generated=await self.generator.answer(request.question,registry,memory=memory,model_id=turn['model_id'])
        except ValueError:
            return {'status':'insufficient_budget','answer':'','evidence':[]}
        if generated['status'] not in {'complete','partial'}:
            return generated
        # Do not persist or return an answer if source/alias changed during the model call.
        try:
            fresh=await EvidenceRegistry.register(indexer,spans,criteria=criteria,budget=remaining)
        except Exception:
            return {'status':'service_error','reason':'evidence_unavailable','answer':'','citations':[]}
        if fresh.items!=registry.items:
            return {'status':'stale_evidence','answer':'','citations':[]}
        saved=await self.store.commit_answer(principal.id,conversation_id,turn,
                                             generated['answer'],generated['citations'])
        generated.update(saved, memory_status=memory.status,
                         retrieval_count=result.get('retrieval_count'))
        return generated
