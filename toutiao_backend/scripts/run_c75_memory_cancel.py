"""C75 剩余链路：长对话滚动摘要、重新生成与取消（单一批次预算）。

顺序经过编排以覆盖全部四项验证且不超过 10 次外部模型调用：
1. 7 轮真实问答（7 次）
2. 重新生成第 7 轮回答（1 次），验证 v1/v2 版本保留
3. 第 8 轮触发滚动摘要（1 次）后开始流式生成，首增量后取消（1 次）

所有调用共用一个 CallBudget（默认 10 次 / 0.02 美元），不自动重试。
"""
import argparse
import asyncio
import json
import os
import sys
import uuid
from pathlib import Path
from time import perf_counter

BACKEND = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(BACKEND))


def parse_args():
    parser = argparse.ArgumentParser(description='C75 memory / regenerate / cancel verification')
    parser.add_argument('--database', required=True)
    parser.add_argument('--index-config', required=True)
    parser.add_argument('--reranker-path', help='Deprecated: use reranker_path in index JSON')
    parser.add_argument('--redis-namespace', default='c75:verify')
    parser.add_argument('--journal', required=True)
    parser.add_argument('--output', required=True)
    parser.add_argument('--model', required=True)
    parser.add_argument('--max-calls', type=int, default=10)
    parser.add_argument('--max-cost', default='0.02')
    parser.add_argument('--input-price', default='0.05')
    parser.add_argument('--output-price', default='0.15')
    parser.add_argument('--output-reserve', type=int, default=2048)
    parser.add_argument('--fake-model', action='store_true')
    parser.add_argument('--c65-confirmed', action='store_true')
    parser.add_argument('--human-review-confirmed', action='store_true')
    parser.add_argument('--cost-authorized', action='store_true')
    return parser.parse_args()


class StreamingMeteredManager:
    """Adds budget accounting to ModelManager.stream (reservation via guarded factory)."""

    def __init__(self, inner, budget):
        self.inner = inner
        self.budget = budget
        self.settings = inner.settings

    async def structured(self, *args, **kwargs):
        return await self.inner.structured(*args, **kwargs)

    async def generate(self, *args, **kwargs):
        return await self.inner.generate(*args, **kwargs)

    async def stream(self, messages, *, model_id=None, response_schema=None):
        from services.llm import ModelManager
        usage = None
        try:
            async for chunk in ModelManager.stream(self.inner, messages, model_id=model_id,
                                                   response_schema=response_schema):
                if chunk.done:
                    usage = chunk.usage
                yield chunk
            await self.budget.record_usage(usage)
        except BaseException:
            await self.budget.record_usage(None)
            raise


def install_fake(inner):
    from contextlib import asynccontextmanager
    from langchain_core.messages import AIMessage, AIMessageChunk

    class Fake:
        def __init__(self):
            self.schema = None

        def with_structured_output(self, schema, **kwargs):
            self.schema = schema
            return self

        async def ainvoke(self, prompt):
            schema = self.schema
            if schema is None:
                return AIMessage(content='离线摘要：早期讨论了大石峡水利枢纽最大坝高247米。',
                                 usage_metadata={'input_tokens': 20, 'output_tokens': 10, 'total_tokens': 30})
            name = schema.__name__ if hasattr(schema, '__name__') else ''
            if name == 'AnswerDraft':
                parsed = schema(status='complete', answer='离线干跑回答 [E1]')
            elif name == 'JudgeDecision':
                parsed = schema(supported=True, reason='离线干跑')
            else:
                raise RuntimeError(name)
            return {'parsed': parsed, 'raw': AIMessage(content='ok', usage_metadata={
                'input_tokens': 20, 'output_tokens': 10, 'total_tokens': 30})}

        async def astream(self, prompt):
            for piece in ('离线', '干跑'):
                yield AIMessageChunk(content=piece, response_metadata={'finish_reason': 'stop'})
            yield AIMessageChunk(content='', usage_metadata={'input_tokens': 20, 'output_tokens': 10,
                                                            'total_tokens': 30})

    @asynccontextmanager
    async def factory(spec, policy):
        yield Fake()
    inner._factory = factory


async def main():
    args = parse_args()
    if not (args.c65_confirmed and args.human_review_confirmed and args.cost_authorized):
        raise SystemExit('explicit confirmations required')
    from sqlalchemy import select
    from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine
    import redis.asyncio as redis
    from config.cache_conf import REDIS_HOST, REDIS_PORT, REDIS_DB
    from config.db_conf import async_engine
    from config.index_conf import IndexSettings
    from config.llm_conf import load_model_settings
    from crud import users as user_crud
    from models.chat_request import ChatRequestState
    from models.conversation import AnswerVersion, ChatMessage, ConversationSummary
    from models.users import User
    from services.answer import AnswerService
    from services.chat.execution import ChatExecution
    from services.chat.limits import ChatLimiter
    from services.chat.requests import RequestStore
    from services.conversations.store import ConversationStore
    from services.rag.generation import answer_model_settings
    from services.rag.search import open_search
    from evaluation.budget_guard import CallBudget, guarded_manager

    engine = create_async_engine(async_engine.url.set(database=args.database))
    sessions = async_sessionmaker(engine, expire_on_commit=False)
    client = redis.Redis(host=REDIS_HOST, port=REDIS_PORT, db=REDIS_DB, decode_responses=True)
    limiter = ChatLimiter(client, namespace=args.redis_namespace)
    execution = ChatExecution(RequestStore(sessions), limiter)
    store = ConversationStore(sessions)
    settings = load_model_settings()
    model_settings = answer_model_settings(settings, model_id=args.model, output_tokens=args.output_reserve,
                                           declared_provider_max_output=65536)
    budget = CallBudget(args.journal, max_calls=args.max_calls, max_cost=args.max_cost,
                        input_price=args.input_price, output_price=args.output_price,
                        input_reserve=8192, output_reserve=args.output_reserve, model_id=args.model)
    manager = guarded_manager(model_settings, budget)
    if args.fake_model:
        install_fake(manager)
    streaming = StreamingMeteredManager(manager, budget)

    async with open_search(IndexSettings.model_validate_json(Path(args.index_config).read_text()),
                           sessions, args.reranker_path, manager=manager) as search:
        service = AnswerService(sessions, manager, search, answer_manager=manager)
        stream_service = AnswerService(sessions, manager, search, answer_manager=streaming)

        async with sessions.begin() as session:
            user = (await session.execute(select(User).where(User.username == 's05-eval'))).scalar_one_or_none()
            if user is None:
                user = User(username='s05-eval', password='x', phone='0')
                session.add(user)
                await session.flush()
            user_id = user.id
            token = await user_crud.create_token(session, user_id)

        report = {'model': args.model, 'max_calls': args.max_calls, 'max_cost': args.max_cost,
                  'steps': []}

        def note(step, **kw):
            kw['step'] = step
            report['steps'].append(kw)
            print(json.dumps(kw, ensure_ascii=False), flush=True)

        conversation = await store.create(user_id, 'C75长对话验证', args.model)
        turns = [
            '请详细介绍新疆大石峡水利枢纽工程：最大坝高是多少，创造了什么世界纪录，计划何时完工？请分点说明，尽量详细。',
            '请详细介绍引汉济渭工程黄池沟配水枢纽：通水后每年向关中地区调水多少，受益人口多少，在整个工程中起什么作用？请分点说明，尽量详细。',
            '请详细介绍我国首台15米口径亚毫米波望远镜：在哪里启动建设，由哪个机构牵头，主要用于研究什么？请分点说明，尽量详细。',
            '请详细介绍国家电投广东廉江核电项目：规划建设多少台三代核电机组，建成后年发电量多少，对哪个区域有意义？请分点说明，尽量详细。',
            '请详细介绍南水北调东线一期工程的调水情况：计划向哪个省调水多少，主要补充哪些用水？请分点说明，尽量详细。',
            '请详细介绍甘肃尕日塘秦刻石的认定情况：被认定为什么朝代的刻石，内容涉及什么，有什么历史意义？请分点说明，尽量详细。',
            '请详细介绍中国标准智能市域列车：在哪里亮相，最高运行时速多少，应用了哪些技术？请分点说明，尽量详细。',
        ]
        for index, question in enumerate(turns, 1):
            if budget.calls >= args.max_calls:
                note('stop', reason='call_budget_exhausted', turn=index)
                break
            started = perf_counter()
            try:
                result = await service.answer(token, conversation, {'question': question})
                memory = await service.memory.snapshot(user_id, conversation)
                note('turn', turn=index, status=result.get('status'),
                     answer_chars=len(result.get('answer') or ''),
                     memory_status=result.get('memory_status'),
                     memory_tokens=service.memory.cost(memory['summary'], memory['messages']),
                     summary_present=bool(memory['summary']), elapsed=round(perf_counter() - started, 2))
            except Exception as error:
                note('turn', turn=index, status='error', error=type(error).__name__,
                     code=getattr(error, 'code', None))

        # 重新生成第 7 轮回答，验证旧版本保留
        if budget.calls < args.max_calls:
            started = perf_counter()
            try:
                before = await store.history(user_id, conversation, detailed=True)
                regenerate_message = [m for m in before if m['role'] == 'assistant'][-1]['id']
                result = await service.regenerate(token, conversation)
                async with sessions() as session:
                    rows = (await session.execute(select(AnswerVersion).where(
                        AnswerVersion.message_id == regenerate_message).order_by(AnswerVersion.version))).scalars().all()
                    versions = [{'version': r.version, 'chars': len(r.content), 'status': r.status} for r in rows]
                note('regenerate', status=result.get('status'), message_id=regenerate_message,
                     versions=versions, elapsed=round(perf_counter() - started, 2))
            except Exception as error:
                note('regenerate', status='error', error=type(error).__name__,
                     code=getattr(error, 'code', None))

        # 第 8 轮：触发滚动摘要后流式生成，首增量后取消
        if budget.calls < args.max_calls:
            started = perf_counter()
            first = asyncio.Event()
            state = {'deltas': 0, 'text': ''}

            async def on_delta(text):
                state['deltas'] += 1
                state['text'] += text
                first.set()

            question = '我们最早讨论的那条水利工程新闻里，最大坝高和世界纪录分别是什么？请简要回答。'
            payload = {'question': question}
            key = 'c75cancel-' + uuid.uuid4().hex

            async def operation(request_id):
                return await stream_service.answer(token, conversation, payload,
                                                   request_id=request_id, on_delta=on_delta)

            task = asyncio.create_task(execution.run(user_id, conversation, key, {'request': payload}, operation))
            try:
                await asyncio.wait_for(first.wait(), timeout=120)
                await asyncio.sleep(0.3)
                task.cancel()
                try:
                    await task
                except asyncio.CancelledError:
                    pass
                note('cancel', cancelled=True, deltas=state['deltas'],
                     partial_chars=len(state['text']), elapsed=round(perf_counter() - started, 2))
            except Exception as error:
                if not task.done():
                    task.cancel()
                note('cancel', status='error', error=type(error).__name__, deltas=state['deltas'])

            memory = await service.memory.snapshot(user_id, conversation)
            report['memory_after'] = {'summary_present': bool(memory['summary']),
                                      'summary_excerpt': (memory['summary'] or '')[:200],
                                      'through': memory['through'],
                                      'recent_tokens': service.memory.cost(memory['summary'], memory['messages'])}
            async with sessions() as session:
                summaries = (await session.execute(select(ConversationSummary).where(
                    ConversationSummary.conversation_id == conversation))).scalars().all()
                report['summaries'] = [{'through': item.through_sequence, 'valid': item.valid,
                                        'chars': len(item.content), 'excerpt': item.content[:200]}
                                       for item in summaries]
                rows = (await session.execute(select(ChatRequestState).where(
                    ChatRequestState.conversation_id == conversation))).scalars().all()
                report['cancel_requests'] = [{'status': r.status, 'result_code': r.result_code,
                                              'partial_chars': len(r.partial_text or '')} for r in rows]
                versions = (await session.execute(select(AnswerVersion).where(
                    AnswerVersion.message_id.in_(select(ChatMessage.id).where(
                        ChatMessage.conversation_id == conversation))))).scalars().all()
                report['answer_versions'] = len(versions)

        report['budget'] = {'calls': budget.calls, 'reserved_cost': str(budget.reserved),
                            'stopped': budget.stopped}
        Path(args.output).write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding='utf-8')
        os.chmod(args.output, 0o600)
        print(json.dumps(report['budget'], ensure_ascii=False))


asyncio.run(main())
