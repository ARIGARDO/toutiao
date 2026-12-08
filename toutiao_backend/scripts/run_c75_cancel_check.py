"""C75 取消终态补充验证（单批次，最多 2 次 Flash）。"""
import argparse, asyncio, json, os, sys, uuid
from pathlib import Path
from time import perf_counter
BACKEND = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(BACKEND))

def args_parse():
    p = argparse.ArgumentParser()
    p.add_argument('--model', required=True)
    p.add_argument('--input-price', required=True)
    p.add_argument('--output-price', required=True)
    p.add_argument('--database', required=True); p.add_argument('--index-config', required=True)
    p.add_argument('--reranker-path', help='Deprecated: use reranker_path in index JSON'); p.add_argument('--journal', required=True)
    p.add_argument('--output', required=True); p.add_argument('--redis-namespace', default='c75cancel')
    p.add_argument('--max-calls', type=int, default=2); p.add_argument('--max-cost', default='0.01')
    p.add_argument('--c65-confirmed', action='store_true'); p.add_argument('--human-review-confirmed', action='store_true')
    p.add_argument('--cost-authorized', action='store_true')
    return p.parse_args()

class StreamingMeteredManager:
    def __init__(self, inner, budget):
        self.inner = inner; self.budget = budget; self.settings = inner.settings
    async def structured(self, *a, **k): return await self.inner.structured(*a, **k)
    async def generate(self, *a, **k): return await self.inner.generate(*a, **k)
    async def stream(self, messages, *, model_id=None, response_schema=None):
        from services.llm import ModelManager
        usage = None
        try:
            async for chunk in ModelManager.stream(self.inner, messages, model_id=model_id, response_schema=response_schema):
                if chunk.done: usage = chunk.usage
                yield chunk
            await self.budget.record_usage(usage)
        except BaseException:
            await self.budget.record_usage(None); raise

async def main():
    args = args_parse()
    if not (args.c65_confirmed and args.human_review_confirmed and args.cost_authorized):
        raise SystemExit('confirmations required')
    from sqlalchemy import select
    from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine
    import redis.asyncio as redis
    from config.cache_conf import REDIS_HOST, REDIS_PORT, REDIS_DB
    from config.db_conf import async_engine
    from config.index_conf import IndexSettings
    from config.llm_conf import load_model_settings
    from crud import users as user_crud
    from models.chat_request import ChatRequestState
    from models.conversation import AnswerVersion, ChatMessage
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
    model_id = settings.select(args.model).id
    model_settings = answer_model_settings(settings, model_id=model_id, output_tokens=2048,
                                           declared_provider_max_output=65536)
    budget = CallBudget(args.journal, max_calls=args.max_calls, max_cost=args.max_cost,
                        input_price=args.input_price, output_price=args.output_price, input_reserve=8192,
                        output_reserve=2048, model_id=model_id)
    manager = guarded_manager(model_settings, budget)
    streaming = StreamingMeteredManager(manager, budget)
    async with open_search(IndexSettings.model_validate_json(Path(args.index_config).read_text()),
                           sessions, args.reranker_path, manager=manager) as search:
        service = AnswerService(sessions, manager, search, answer_manager=streaming)
        async with sessions.begin() as session:
            user = (await session.execute(select(User).where(User.username == 's05-eval'))).scalar_one_or_none()
            if user is None:
                user = User(username='s05-eval', password='x', phone='0'); session.add(user); await session.flush()
            user_id = user.id
            token = await user_crud.create_token(session, user_id)
        conversation = await store.create(user_id, 'C75取消补充验证', model_id)
        payload = {'question': '请详细总结全国两会的召开日期、主要议程和经济社会目标，尽量完整。'}
        key = 'c75cancel2-' + uuid.uuid4().hex
        first = asyncio.Event(); state = {'deltas': 0, 'chars': 0}
        async def on_delta(text):
            state['deltas'] += 1; state['chars'] += len(text); first.set()
        async def operation(request_id):
            return await service.answer(token, conversation, payload, request_id=request_id, on_delta=on_delta)
        started = perf_counter(); task = asyncio.create_task(
            execution.run(user_id, conversation, key, {'request': payload}, operation))
        result = {'cancelled': False}
        try:
            await asyncio.wait_for(first.wait(), timeout=120)
            await asyncio.sleep(0.5)
            task.cancel()
            try: await task
            except asyncio.CancelledError: result['cancelled'] = True
            result.update(deltas=state['deltas'], partial_chars=state['chars'],
                          elapsed=round(perf_counter() - started, 2))
        except Exception as error:
            if not task.done(): task.cancel()
            result.update(error=type(error).__name__, deltas=state['deltas'])
        async with sessions() as session:
            rows = (await session.execute(select(ChatRequestState).where(
                ChatRequestState.conversation_id == conversation))).scalars().all()
            result['requests'] = [{'status': r.status, 'result_code': r.result_code,
                                   'partial_chars': len(r.partial_text or '')} for r in rows]
            versions = (await session.execute(select(AnswerVersion).where(
                AnswerVersion.message_id.in_(select(ChatMessage.id).where(
                    ChatMessage.conversation_id == conversation))))).scalars().all()
            result['versions'] = len(versions)
        result['budget'] = {'calls': budget.calls, 'reserved': str(budget.reserved), 'stopped': budget.stopped}
        Path(args.output).write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding='utf-8')
        os.chmod(args.output, 0o600)
        print(json.dumps(result, ensure_ascii=False))
    budget.close(); await client.aclose(); await engine.dispose()

asyncio.run(main())
