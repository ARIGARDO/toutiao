"""S06 Agent 服务入口：认证、路由、统计直连、RAG 复用与 Agent 执行、会话提交。

不接正式 UI；通过独立入口（脚本/测试）调用。所有模型与工具调用共享任务预算，
最终回答仍复用一期证据注册与引用校验。
"""
import asyncio
from datetime import datetime
from zoneinfo import ZoneInfo

from pydantic import BaseModel, ConfigDict, Field

from models.users import User
from services.rag.budget import ConservativeCounter, allocate_budget
from services.rag.context import ContextBuilder
from services.rag.evidence import EvidenceRegistry
from services.answer import AnswerService
from services.rag.generation import GenerationService
from services.rag.reference import resolve_reference
from services.conversations.store import ConversationStore
from services.memory import MemoryService
from services.rag.budget import ConservativeCounter, allocate_budget
from services.rag.generation import SYSTEM as ANSWER_SYSTEM, AnswerDraft
from utils.auth import get_current_user

from .budget import BudgetExhausted, TaskBudget
from .graph import AgentOutcome, AgentRunner
from .routing import Router, should_upgrade_after_rag
from .tools import NewsStatsArgs, ToolContext, build_default_registry, format_stats_result


class AgentTaskRequest(BaseModel):
    model_config = ConfigDict(extra='forbid', strict=True)
    question: str = Field(min_length=1, max_length=4096)
    news_id: int | None = Field(default=None, gt=0)
    category_id: int | None = Field(default=None, gt=0)
    mode: str = Field(default='auto', pattern=r'^(auto|manual|rag|agent)$')
    rewrite: bool = False


def parse_stats_args(question, *, category_id=None):
    if '浏览量' in question:
        metric = 'views_total'
    elif '分类' in question or '各分类' in question:
        metric = 'category_count'
    elif '每月' in question or '按月' in question:
        metric = 'publish_by_month'
    else:
        metric = 'news_count'
    return NewsStatsArgs(metric=metric, category_id=category_id)


class AgentService:
    def __init__(self, sessions, manager, search, source, *, model_id='agnes-flash', agent_step_delay=0.0,
                 answer_manager=None):
        self.sessions = sessions
        self.source = source
        self.manager = manager
        self.answer_manager = answer_manager or manager
        self.search = search
        self.source = source
        self.model_id = model_id
        self.store = ConversationStore(sessions)
        self.memory = MemoryService(sessions, manager)
        self.router = Router(manager, model_id=model_id)
        self.registry = build_default_registry(coordinator=search, source=source, sessions=sessions,
                                               indexer=search.retrieval.validator)
        self.answer_service = AnswerService(sessions, manager, search, answer_manager=self.answer_manager)
        self.agent_step_delay = agent_step_delay

    async def _authenticate(self, authorization):
        if not isinstance(authorization, str) or not authorization.strip():
            raise PermissionError('authorization required')
        async with self.sessions() as session:
            principal = await get_current_user(authorization=authorization, db=session)
        if not isinstance(principal, User) or type(principal.id) is not int or principal.id <= 0:
            raise PermissionError('authenticated principal required')
        return principal

    async def answer(self, authorization, conversation_id, request, *, request_id=None, now=None, on_event=None, on_delta=None, force_route=None):
        principal = await self._authenticate(authorization)
        request = AgentTaskRequest.model_validate(request)
        request.mode = 'manual' if request.mode == 'rag' else 'auto'
        now = now or datetime.now(ZoneInfo('Asia/Shanghai'))
        budget = TaskBudget()
        if force_route in {'agent', 'stats', 'rag'}:
            from .routing import RouteDecision
            decision = RouteDecision(force_route, 'requested_mode', f'product_mode_{force_route}')
        else:
            context = None
            try:
                snapshot = await self.memory.snapshot(principal.id, conversation_id)
                recent = [m for m in snapshot['messages'][-4:] if m['role'] in {'user', 'assistant'}]
                context = '\n'.join(('%s: %s' % (m['role'], m['content'][:300])) for m in recent)
            except Exception:
                context = None
            decision = await self.router.decide(request.question, news_id=request.news_id,
                                               category_id=request.category_id, mode=request.mode,
                                               budget=budget, context=context)
        if on_event is not None:
            await on_event('route', {'route': decision.route, 'source': decision.source,
                                     'reason': decision.reason})
        if decision.route == 'stats' and request.news_id is None:
            return await self._answer_stats(principal, conversation_id, request, decision,
                                            request_id=request_id, now=now)
        if decision.route == 'agent':
            return await self._answer_agent(principal, conversation_id, request, decision,
                                            request_id=request_id, now=now, budget=budget,
                                            initial_evidence=[], on_event=on_event, on_delta=on_delta)
        # RAG 路线：标准检索→证据→生成；仅在未产生有效回答且满足 R-01 时升级
        return await self._answer_rag(principal, conversation_id, request, decision,
                                      request_id=request_id, now=now, budget=budget, on_event=on_event,
                                      on_delta=on_delta)

    async def _answer_rag(self, principal, conversation_id, request, decision, *, request_id, now, budget, on_event=None, on_delta=None):
        turn = await self.store.begin_turn(principal.id, conversation_id, request.question,
                                           self.manager.settings, request_scope=request.model_dump())
        memory = await self.memory.prepare(principal.id, conversation_id, budget=1536,
                                           exclude_message_id=turn['message_id'])
        try:
            resolved = await resolve_reference(request.question, memory, self.manager, model_id=self.model_id)
            if resolved['status'] == 'clarification_required':
                return {'status': 'clarification_required', 'answer': '', 'citations': [],
                        'route': 'rag', 'route_reason': 'unresolved_reference'}
            reference = resolved['reference']
        except Exception:
            reference = None
        probe = await self.search.search(request.question, now=now, mode='hybrid_rerank', top_k=5,
                                         news_id=request.news_id, category_id=request.category_id,
                                         rewrite=False, model_id=self.model_id, context_terms=reference,
                                         include_criteria=True)
        evidence = probe.get('evidence') or []
        probe_criteria = probe.get('_criteria')
        result = {'status': 'insufficient', 'answer': '', 'citations': []}
        if probe.get('status') == 'ok' and evidence:
            try:
                await self.store.record_resolution(principal.id, conversation_id, turn,
                                                   {'criteria': probe_criteria.model_dump(mode='json') if probe_criteria is not None else None,
                                                    'time_kind': probe.get('time_kind'), 'reference': reference})
                spans = await ContextBuilder(self.search.retrieval.validator).build(evidence, budget=3072)
                registry = await EvidenceRegistry.register(self.search.retrieval.validator, spans, budget=3072)
                if registry.items:
                    result = await GenerationService(getattr(self, 'answer_manager', self.manager)).answer(
                        request.question, registry, memory=memory, model_id=self.model_id,
                        on_delta=on_delta)
            except Exception:
                result = {'status': 'service_error', 'answer': '', 'citations': []}
        if result.get('status') == 'insufficient':
            upgrade, reason = should_upgrade_after_rag(
                mode=request.mode, rag_result={'status': 'insufficient', 'evidence': evidence},
                question=request.question, upgrade_used=False, has_budget=budget.answer_available())
            if upgrade:
                from .routing import RouteDecision
                decision = RouteDecision('agent', 'r01_upgrade', reason)
                return await self._answer_agent(principal, conversation_id, request, decision,
                                                request_id=request_id, now=now, budget=budget,
                                                initial_evidence=evidence, turn=turn, memory=memory,
                                                on_event=on_event, on_delta=on_delta)
        if result.get('status') in {'complete', 'partial'} and result.get('answer'):
            saved = await self.store.commit_answer(principal.id, conversation_id, turn, result['answer'],
                                                   result.get('citations') or [], request_id=request_id,
                                                   trace=[{'tool':'search_news','status':'ok',
                                                           'summary':f'检索到 {len(evidence)} 条证据'}])
        else:
            saved = await self.store.commit_answer(principal.id, conversation_id, turn,
                                                   result.get('answer') or '证据不足，未能生成回答。', [],
                                                   request_id=request_id,
                                                   trace=[{'tool':'search_news','status':'ok',
                                                           'summary':f'检索到 {len(evidence)} 条证据'}])
        return {'status': result.get('status'), 'answer': result.get('answer', ''),
                'citations': result.get('citations') or [], 'route': 'rag',
                'route_reason': decision.reason, 'usage': result.get('usage'),
                'usage_source': result.get('usage_source', 'unknown'), **saved}

    async def regenerate(self, authorization, conversation_id, *, request_id=None, on_event=None, on_delta=None):
        principal = await self._authenticate(authorization)
        state = await self.store.regeneration_state(principal.id, conversation_id)
        scope = dict(state['request_scope'])
        mode = scope.get('mode', 'rag')
        question = state['question']
        news_id = scope.get('news_id')
        category_id = scope.get('category_id')
        budget = TaskBudget()
        decision = await self.router.decide(question, news_id=news_id, category_id=category_id,
                                           mode='manual' if mode == 'rag' else 'auto', budget=budget)
        if on_event is not None:
            await on_event('route', {'route': decision.route, 'source': decision.source,
                                     'reason': decision.reason, 'regenerate': True})
        if decision.route != 'agent':
            result = await self.answer_service.regenerate(authorization, conversation_id,
                                                          request_id=request_id, on_delta=on_delta)
            result['route'] = 'rag'
            result['route_reason'] = decision.reason
            return result
        memory = await self.memory.prepare(principal.id, conversation_id, budget=1536,
                                           exclude_from_sequence=state['question_sequence'],
                                           expected_last_sequence=state['answer_sequence'])
        runner = AgentRunner(manager=getattr(self, 'answer_manager', self.manager), registry=self.registry,
                             indexer=self.search.retrieval.validator, model_id=self.model_id,
                             budget=budget, memory=memory, on_event=on_event, on_delta=on_delta)
        outcome = await runner.run(question=question, user_id=principal.id, news_id=news_id,
                                   category_id=category_id, mode='auto')
        if outcome.status not in {'complete', 'partial'} or not outcome.answer:
            return {'status': outcome.status, 'answer': outcome.answer or '', 'citations': [],
                    'route': 'agent', 'route_reason': decision.reason,
                    'tool_trace': outcome.tool_trace, 'budget': outcome.budget,
                    'error': outcome.error}
        version_id = await self.store.regenerate(principal.id, conversation_id, state['message_id'],
                                                 outcome.answer, expected_revision=state['revision'],
                                                 expected_model=state['model_id'], citations=outcome.citations,
                                                 request_id=request_id, trace=outcome.tool_trace)
        saved = {'answer_version_id': version_id}
        return {'status': outcome.status, 'answer': outcome.answer, 'citations': outcome.citations,
                'route': 'agent', 'route_reason': decision.reason, 'tool_trace': outcome.tool_trace,
                'budget': outcome.budget, 'usage': {'input_tokens': outcome.budget.get('input_tokens', 0),
                                                    'output_tokens': outcome.budget.get('output_tokens', 0),
                                                    'total_tokens': outcome.budget.get('input_tokens', 0)
                                                    + outcome.budget.get('output_tokens', 0)},
                'usage_source': 'actual', **saved}

    async def _answer_stats(self, principal, conversation_id, request, decision, *, request_id, now):
        turn = await self.store.begin_turn(principal.id, conversation_id, request.question,
                                           self.manager.settings, request_scope=request.model_dump())
        args = parse_stats_args(request.question, category_id=request.category_id)
        ctx = ToolContext(user_id=principal.id, news_id=request.news_id, category_id=request.category_id)
        result = await self.registry.execute('news_stats', args.model_dump(), ctx, now=now)
        if result.status != 'ok':
            answer = '统计服务暂不可用，请稍后重试。' if result.status == 'error' else '当前范围不支持该统计请求。'
            saved = await self.store.commit_answer(principal.id, conversation_id, turn, answer, [],
                                                   request_id=request_id,
                                                   trace=[{'tool':'news_stats','status':'ok','summary':'统计查询'}])
            return {'status': 'insufficient', 'answer': answer, 'citations': [],
                    'route': 'stats', 'route_reason': decision.reason, 'tool_status': result.status,
                    **saved}
        data = result.data.get('result')
        answer = format_stats_result(result.data.get('metric'), data,
                                     result.data.get('criteria'), result.data.get('queried_at'))
        saved = await self.store.commit_answer(principal.id, conversation_id, turn, answer, [],
                                               request_id=request_id,
                                               trace=[{'tool':'news_stats','status':'ok','summary':'统计查询'}])
        return {'status': 'complete', 'answer': answer, 'citations': [], 'route': 'stats',
                'route_reason': decision.reason, 'statistics': result.data, **saved}

    async def _answer_agent(self, principal, conversation_id, request, decision, *, request_id, now,
                            budget, initial_evidence, turn=None, memory=None, on_event=None, on_delta=None):
        if turn is None:
            turn = await self.store.begin_turn(principal.id, conversation_id, request.question,
                                               self.manager.settings, request_scope=request.model_dump())
        if memory is None:
            memory = await self.memory.prepare(principal.id, conversation_id, budget=1536,
                                               exclude_message_id=turn['message_id'])
        runner = AgentRunner(manager=getattr(self, 'answer_manager', self.manager), registry=self.registry,
                             indexer=self.search.retrieval.validator, model_id=self.model_id,
                             budget=budget, now=now, memory=memory, on_event=on_event,
                             step_delay=self.agent_step_delay, on_delta=on_delta)
        # R-01 upgrade must carry the RAG evidence into the agent task.

        outcome: AgentOutcome = await runner.run(question=request.question, user_id=principal.id,
                                                 news_id=request.news_id,
                                                 category_id=request.category_id, mode=request.mode,
                                                 initial_evidence=initial_evidence)
        if outcome.evidence and not initial_evidence:
            pass
        status = outcome.status
        if status in {'complete', 'partial'} and outcome.answer:
            saved = await self.store.commit_answer(principal.id, conversation_id, turn,
                                                   outcome.answer, outcome.citations,
                                                   request_id=request_id, trace=outcome.tool_trace)
        else:
            if status == 'error':
                status = 'service_error'
            fallback = {
                'insufficient': '现有信息不足，请补充更具体的问题或指定新闻后重试。',
                'budget_exhausted': '本次分析预算已用完，请稍后重试。',
                'service_error': '生成服务暂时不可用，请稍后重试。',
            }.get(status, '暂时无法完成回答，请补充问题后重试。')
            saved = await self.store.commit_answer(principal.id, conversation_id, turn,
                                                   outcome.answer or fallback,
                                                   [], request_id=request_id, trace=outcome.tool_trace)
        return {'status': status, 'answer': outcome.answer, 'citations': outcome.citations,
                'route': 'agent', 'route_reason': decision.reason, 'tool_trace': outcome.tool_trace,
                'error_code': outcome.error,
                'budget': outcome.budget, 'usage': {'input_tokens': outcome.budget.get('input_tokens', 0),
                                                   'output_tokens': outcome.budget.get('output_tokens', 0),
                                                   'total_tokens': outcome.budget.get('input_tokens', 0)
                                                   + outcome.budget.get('output_tokens', 0)},
                'usage_source': 'actual', 'error': outcome.error, **saved}
