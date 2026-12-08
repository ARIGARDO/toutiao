"""S06 Agent 服务入口：认证、路由、统计直连、RAG 复用与 Agent 执行、会话提交。

不接正式 UI；通过独立入口（脚本/测试）调用。所有模型与工具调用共享任务预算，
最终回答仍复用一期证据注册与引用校验。
"""
import asyncio
import logging
import re
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

from pydantic import BaseModel, ConfigDict, Field

from models.users import User
from services.rag.budget import ConservativeCounter, allocate_budget
from services.rag.context import ContextBuilder
from services.rag.evidence import EvidenceRegistry
from services.answer import AnswerService
from services.rag.generation import GenerationService
from services.rag.reference import resolve_reference
from services.rag.followup import restore
from services.rag.query_analysis import understand_query, catalog_has_extra_filter
from services.rag.temporal import parse_time, SHANGHAI
from services.agent.catalog import build_catalog
from crud.news import get_categories, get_category_id_by_name
from services.conversations.store import ConversationStore
from services.memory import MemoryService
from services.rag.budget import ConservativeCounter, allocate_budget
from services.rag.generation import SYSTEM as ANSWER_SYSTEM, AnswerDraft
from utils.auth import get_current_user

from .budget import BudgetExhausted, TaskBudget
from .graph import AgentOutcome, AgentRunner
from .routing import Router, should_upgrade_after_rag
from .tools import NewsStatsArgs, ToolContext, build_default_registry, format_stats_result

logger = logging.getLogger(__name__)


def is_explicit_task_cancellation(text):
    """A model-proposed cancellation must be corroborated by the user's own command."""
    command = r'(?:取消|停止|算了|作罢|不用了|不需要了|别继续|撤销)'
    target = r'(?:这个|该|当前|之前的|上一个|这次|刚才的)?(?:任务|请求|问题|操作|事情)?'
    return bool(re.fullmatch(
        rf'\s*(?:请|麻烦)?(?:帮我)?(?:把|将)?(?:{command}{target}|{target}{command})'
        r'(?:吧|了)?[。！!，,\s]*', text))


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

    async def _category_names(self):
        async with self.sessions() as session:
            categories = await get_categories(session)
        return [item.name for item in categories]

    async def _category_id(self, name):
        async with self.sessions() as session:
            return await get_category_id_by_name(session, name)

    async def answer(self, authorization, conversation_id, request, *, request_id=None, now=None, on_event=None, on_delta=None, force_route=None):
        principal = await self._authenticate(authorization)
        request = AgentTaskRequest.model_validate(request)
        request.mode = 'manual' if request.mode == 'rag' else 'auto'
        now = now or datetime.now(ZoneInfo('Asia/Shanghai'))
        budget = TaskBudget()
        snapshot = await self.memory.snapshot(principal.id, conversation_id)
        history = snapshot['messages']
        category_names = await self._category_names()
        pending = snapshot.get('pending_task')
        original = request.question
        from .routing import RouteDecision
        plan = None
        # An explicitly scoped, first-turn question can use the existing RAG fast path.
        fast = (not history and request.news_id is not None and len(original) <= 100
                and not any(mark in original for mark in '，,；;。'))
        if fast and force_route is None:
            decision = RouteDecision('rag', 'fast_path', 'scoped_first_turn')
        else:
            plan = await understand_query(original, history, pending, manager=self.manager,
                                          model_id=self.model_id, budget=budget, now=now,
                                          category_names=category_names)
            if plan.action == 'cancel' and is_explicit_task_cancellation(original):
                turn = await self.store.begin_turn(principal.id, conversation_id, original,
                                                    self.manager.settings, request_scope=request.model_dump())
                answer = '好的，已取消之前的任务。' if pending else '当前没有待取消的任务。'
                saved = await self.store.commit_answer(principal.id, conversation_id, turn, answer, [],
                                                       request_id=request_id)
                return {'status':'complete', 'answer':answer, 'citations':[], **saved}
            if plan.action == 'cancel':
                logger.warning('discarded uncorroborated cancellation decision')
                try:
                    plan = await understand_query(original, history, pending, manager=self.manager,
                                                  model_id=self.model_id, budget=budget, now=now,
                                                  correction=True, category_names=category_names)
                except BudgetExhausted:
                    raise
                except Exception:
                    logger.warning('cancellation correction failed; retaining original task')
                if plan.action == 'cancel':
                    # Preserve every goal rather than accept the contradictory action.
                    plan = plan.model_copy(update={'action':'new', 'question':original, 'route':'agent',
                                                   'objectives':[original], 'pending':[],
                                                   'clarification':'', 'can_execute':True})
            if not plan.can_execute:
                turn = await self.store.begin_turn(principal.id, conversation_id, original,
                                                    self.manager.settings, request_scope=request.model_dump())
                state = {'question':plan.question, 'objectives':plan.objectives, 'pending':plan.pending,
                         'clarification':plan.clarification}
                saved = await self.store.commit_answer(principal.id, conversation_id, turn, plan.clarification, [],
                                                       request_id=request_id, task_state=state)
                return {'status':'clarification_required', 'answer':plan.clarification, 'citations':[], **saved}
            selected = force_route if force_route in {'agent','stats','rag'} else plan.route
            proposed_catalog = selected == 'catalog'
            mentioned = [name for name in category_names if name in original]
            category_mismatch = bool(plan.category_name and
                                     (plan.category_name not in category_names or
                                      (mentioned and plan.category_name not in mentioned)))
            if selected == 'catalog' and (category_mismatch or not plan.catalog_full_category or
                                           parse_time(plan.question, now=now).kind != 'none' or
                                           parse_time(original, now=now).kind != 'none'):
                # The catalogue does not yet implement topic or date filtering.
                selected = 'agent'
            if selected == 'catalog':
                try:
                    filtered = await catalog_has_extra_filter(plan.question, plan.category_name or '',
                        manager=self.manager, model_id=self.model_id, budget=budget)
                except BudgetExhausted:
                    raise
                except Exception:
                    filtered = True  # Do not drop constraints when validation fails.
                if filtered:
                    selected = 'agent'
            if ((plan.pending and plan.route != 'catalog') or
                    (len(plan.objectives) > 1 and plan.route not in {'catalog','agent'})) and force_route != 'rag':
                selected = 'agent'
            catalog_fallback = proposed_catalog and selected != 'catalog'
            if (catalog_fallback and len(mentioned) == 1 and len(plan.objectives) <= 1
                    and request.category_id is None and request.news_id is None):
                category_id = await self._category_id(mentioned[0])
                if category_id is not None:
                    request = request.model_copy(update={'category_id':category_id})
            decision = RouteDecision(selected, 'understanding', plan.action)
            request = request.model_copy(update={'question':original if catalog_fallback else plan.question})
        # Preserve user-specified publication windows independently of model tool arguments.
        candidate_scope = parse_time(original, now=now)
        publication_scope = (candidate_scope if candidate_scope.kind == 'publication' and
                             (candidate_scope.source == 'default_recent_seven_days' or
                              re.search(r'发布|发表|报道|刊发|出版|最近|近期|今天|昨天', original)) else None)
        if on_event is not None:
            await on_event('route', {'route': decision.route, 'source': decision.source,
                                     'reason': decision.reason})
        if decision.route == 'catalog':
            turn = await self.store.begin_turn(principal.id, conversation_id, original,
                                               self.manager.settings, request_scope=request.model_dump())
            if request.news_id is not None:
                answer = '当前限定为单篇新闻，请切换到全部新闻后再查看分类列表。'
                saved = await self.store.commit_answer(principal.id, conversation_id, turn, answer, [], request_id=request_id)
                return {'status':'clarification_required','answer':answer,'citations':[], **saved}
            if request.category_id is None and not plan.category_name:
                answer = '请告诉我想查看哪个新闻分类。'
                state = {'question':plan.question,'objectives':plan.objectives,'pending':['新闻分类'],'clarification':answer}
                saved = await self.store.commit_answer(principal.id, conversation_id, turn, answer, [],
                                                       request_id=request_id, task_state=state)
                return {'status':'clarification_required','answer':answer,'citations':[], **saved}
            result = await build_catalog(self.sessions, self.source, category_id=request.category_id,
                                         category_name=plan.category_name, page=plan.catalog_page,
                                         detail=plan.catalog_detail)
            if on_delta is not None and result.get('answer'):
                await on_delta(result['answer'])
            task_state = None
            if result['status'] == 'clarification_required':
                task_state = {'question':plan.question, 'objectives':plan.objectives,
                              'pending':['新闻分类'], 'clarification':result['answer']}
            elif result.get('has_more'):
                task_state = {'question':plan.question, 'objectives':plan.objectives,
                              'pending':['剩余分类新闻'], 'clarification':'可以继续查看下一页。',
                              'catalog':{'category_name':result['category_name'],
                                         'page':result['page']+1, 'detail':plan.catalog_detail}}
            saved = await self.store.commit_answer(principal.id, conversation_id, turn, result['answer'],
                                                    result['citations'], request_id=request_id, task_state=task_state,
                                                    trace=[{'tool':'category_catalog','status':'ok',
                                                            'summary':f"共 {result.get('total',0)} 条"}])
            return {**result, 'route':'catalog', 'route_reason':'category_catalog', **saved}
        if decision.route == 'stats' and request.news_id is None:
            return await self._answer_stats(principal, conversation_id, request, decision,
                                            request_id=request_id, now=now, original_question=original, plan=plan)
        if decision.route == 'agent':
            return await self._answer_agent(principal, conversation_id, request, decision,
                                            request_id=request_id, now=now, budget=budget,
                                            initial_evidence=[], on_event=on_event, on_delta=on_delta,
                                            original_question=original, plan=plan,
                                            publication_scope=publication_scope)

        async def upgrade(turn, memory, rag_result):
            allowed, reason = should_upgrade_after_rag(mode=request.mode, rag_result=rag_result,
                question=request.question, upgrade_used=False, has_budget=budget.answer_available())
            if not allowed: return None
            upgraded = RouteDecision('agent', 'r01_upgrade', reason)
            if on_event is not None:
                await on_event('route', {'route':'agent','source':'r01_upgrade','reason':reason})
            return await self._answer_agent(principal, conversation_id, request, upgraded,
                request_id=request_id, now=now, budget=budget, initial_evidence=rag_result.get('evidence') or [],
                turn=turn, memory=memory, on_event=on_event, on_delta=on_delta, plan=plan,
                publication_scope=publication_scope)

        raw = request.model_dump(exclude={'mode'})
        raw['question'] = original
        result = await self.answer_service.answer(
            authorization, conversation_id, raw, effective_question=request.question,
            now=now, request_id=request_id, on_delta=on_delta, on_insufficient=upgrade,
            task_plan=plan, publication_scope=publication_scope)
        if 'route' not in result:
            result.update(route='rag', route_reason=decision.reason)
        return result

    async def _answer_rag(self, principal, conversation_id, request, decision, *, request_id, now, budget, on_event=None, on_delta=None):
        turn = await self.store.begin_turn(principal.id, conversation_id, request.question,
                                           self.manager.settings, request_scope=request.model_dump())
        memory = await self.memory.prepare(principal.id, conversation_id, budget=1536,
                                           exclude_message_id=turn['message_id'])
        effective_question = restore(request.question, memory.messages) if memory is not None else request.question
        try:
            resolved = await resolve_reference(effective_question, memory, self.manager, model_id=self.model_id)
            if resolved['status'] == 'clarification_required':
                return {'status': 'clarification_required', 'answer': '', 'citations': [],
                        'route': 'rag', 'route_reason': 'unresolved_reference'}
            reference = resolved['reference']
        except Exception:
            reference = None
        probe = await self.search.search(effective_question, now=now, mode='hybrid_rerank', top_k=5,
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
                        effective_question, registry, memory=memory, model_id=self.model_id,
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

    async def _answer_stats(self, principal, conversation_id, request, decision, *, request_id, now, original_question=None, plan=None):
        turn = await self.store.begin_turn(principal.id, conversation_id, original_question or request.question,
                                           self.manager.settings, request_scope=request.model_dump())
        args = (NewsStatsArgs(metric=plan.stats_metric, category_id=request.category_id)
                if plan is not None and plan.stats_metric else
                parse_stats_args(request.question, category_id=request.category_id))
        constraint = parse_time(request.question, now=now)
        if constraint.kind in {'clarify', 'event'}:
            answer = '请补充要统计的新闻发布时间范围。'
            state = {'question':request.question, 'objectives':['新闻统计'],
                     'pending':['发布时间范围'], 'clarification':answer}
            saved = await self.store.commit_answer(principal.id, conversation_id, turn, answer, [],
                                                   request_id=request_id, task_state=state)
            return {'status':'clarification_required','answer':answer,'citations':[], **saved}
        if constraint.kind == 'publication':
            start = constraint.start.astimezone(SHANGHAI)
            end = constraint.end.astimezone(SHANGHAI)
            # The statistics tool accepts whole calendar days and an inclusive end date.
            if (start.hour, start.minute, start.second, start.microsecond,
                end.hour, end.minute, end.second, end.microsecond) != (0,0,0,0,0,0,0,0):
                answer = '统计目前只支持按自然日指定时间范围，请补充日期。'
                state = {'question':request.question, 'objectives':['新闻统计'],
                         'pending':['自然日范围'], 'clarification':answer}
                saved = await self.store.commit_answer(principal.id, conversation_id, turn, answer, [],
                                                       request_id=request_id, task_state=state)
                return {'status':'clarification_required','answer':answer,'citations':[], **saved}
            args = args.model_copy(update={'date_from':start.date().isoformat(),
                                           'date_to':(end.date()-timedelta(days=1)).isoformat()})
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
                            budget, initial_evidence, turn=None, memory=None, on_event=None, on_delta=None,
                            original_question=None, plan=None, publication_scope=None):
        if turn is None:
            turn = await self.store.begin_turn(principal.id, conversation_id, original_question or request.question,
                                               self.manager.settings, request_scope=request.model_dump())
        if memory is None:
            memory = await self.memory.prepare(principal.id, conversation_id, budget=1536,
                                               exclude_message_id=turn['message_id'])
        runner = AgentRunner(manager=getattr(self, 'answer_manager', self.manager), registry=self.registry,
                             indexer=self.search.retrieval.validator, model_id=self.model_id,
                             budget=budget, now=now, memory=memory, on_event=on_event,
                             step_delay=self.agent_step_delay, on_delta=on_delta)
        # R-01 upgrade must carry the RAG evidence into the agent task.

        effective_question = (request.question if plan is not None or memory is None
                              else restore(request.question, memory.messages))
        outcome: AgentOutcome = await runner.run(question=effective_question, user_id=principal.id,
                                                 news_id=request.news_id,
                                                 category_id=request.category_id, mode=request.mode,
                                                 initial_evidence=initial_evidence,
                                                 task_plan=plan.model_dump() if plan is not None else None,
                                                 publication_scope=publication_scope)
        if outcome.evidence and not initial_evidence:
            pass
        status = outcome.status
        task_state = None
        if plan is not None and plan.pending:
            task_state = {'question':plan.question, 'objectives':plan.objectives, 'pending':plan.pending,
                          'clarification':plan.clarification}
            if outcome.answer and plan.clarification and plan.clarification not in outcome.answer:
                outcome.answer += '\n\n' + plan.clarification
            if outcome.answer: status = 'partial'
        if status in {'complete', 'partial'} and outcome.answer:
            saved = await self.store.commit_answer(principal.id, conversation_id, turn,
                                                   outcome.answer, outcome.citations,
                                                   request_id=request_id, trace=outcome.tool_trace, task_state=task_state)
        else:
            if status == 'error':
                status = 'service_error'
            fallback = {
                'insufficient': '现有信息不足，请补充更具体的问题或指定新闻后重试。',
                'budget_exhausted': '本次分析预算已用完，请稍后重试。',
                'service_error': '生成服务暂时不可用，请稍后重试。',
            }.get(status, '暂时无法完成回答，请补充问题后重试。')
            answer = outcome.answer or fallback
            if task_state and plan.clarification and plan.clarification not in answer:
                answer += '\n\n' + plan.clarification
            saved = await self.store.commit_answer(principal.id, conversation_id, turn,
                                                   answer, [], request_id=request_id,
                                                   trace=outcome.tool_trace, task_state=task_state)
            outcome.answer = answer
        return {'status': status, 'answer': outcome.answer, 'citations': outcome.citations,
                'route': 'agent', 'route_reason': decision.reason, 'tool_trace': outcome.tool_trace,
                'error_code': outcome.error,
                'budget': outcome.budget, 'usage': {'input_tokens': outcome.budget.get('input_tokens', 0),
                                                   'output_tokens': outcome.budget.get('output_tokens', 0),
                                                   'total_tokens': outcome.budget.get('input_tokens', 0)
                                                   + outcome.budget.get('output_tokens', 0)},
                'usage_source': 'actual', 'error': outcome.error, **saved}
