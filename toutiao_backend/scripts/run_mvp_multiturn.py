"""MVP 多轮生成（可选关闭滚动摘要用于消融）。"""
import argparse, asyncio, json, os, sys
from pathlib import Path
from time import perf_counter
BACKEND = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(BACKEND))

def parse_args():
    p = argparse.ArgumentParser()
    p.add_argument('--cases', required=True); p.add_argument('--sha256', required=True)
    p.add_argument('--output', required=True); p.add_argument('--journal', required=True)
    p.add_argument('--database', required=True); p.add_argument('--index-config', required=True)
    p.add_argument('--reranker-path', help='Deprecated: use reranker_path in index JSON'); p.add_argument('--redis-namespace', default='mvp:multi')
    p.add_argument('--model', required=True); p.add_argument('--max-calls', type=int, default=15)
    p.add_argument('--max-cost', default='0.05'); p.add_argument('--output-reserve', type=int, default=2048)
    p.add_argument('--no-summary', action='store_true')
    p.add_argument('--skip-from', help='previous results with ok status are skipped')
    p.add_argument('--c65-confirmed', action='store_true'); p.add_argument('--human-review-confirmed', action='store_true')
    p.add_argument('--cost-authorized', action='store_true')
    return p.parse_args()

async def main():
    args = parse_args()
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
    from models.users import User
    from services.answer import AnswerService
    from services.chat.execution import ChatExecution
    from services.chat.limits import ChatLimiter
    from services.chat.requests import RequestStore
    from services.conversations.store import ConversationStore
    from services.memory import MemoryService
    from services.rag.generation import answer_model_settings
    from services.rag.search import open_search
    from evaluation.budget_guard import CallBudget, guarded_manager
    from evaluation.dataset import validate_dataset
    from evaluation.executor import read_frozen

    source = read_frozen(args.cases, args.sha256)
    cases = validate_dataset([json.loads(l) for l in source.decode().splitlines() if l.strip()], require_verified=True)
    skip = set()
    if args.skip_from:
        for line in Path(args.skip_from).read_text(encoding='utf-8').splitlines():
            if line.strip():
                row = json.loads(line)
                if row.get('status') == 'ok':
                    skip.add(row['id'])
    cases = [case for case in cases if case.id not in skip]
    engine = create_async_engine(async_engine.url.set(database=args.database))
    sessions = async_sessionmaker(engine, expire_on_commit=False)
    client = redis.Redis(host=REDIS_HOST, port=REDIS_PORT, db=REDIS_DB, decode_responses=True)
    limiter = ChatLimiter(client, namespace=args.redis_namespace)
    ChatExecution(RequestStore(sessions), limiter)
    store = ConversationStore(sessions)
    settings = load_model_settings()
    model_settings = answer_model_settings(settings, model_id=args.model, output_tokens=args.output_reserve,
                                           declared_provider_max_output=65536)
    budget = CallBudget(args.journal, max_calls=args.max_calls, max_cost=args.max_cost,
                        input_price='0.05', output_price='0.15', input_reserve=8192,
                        output_reserve=args.output_reserve, model_id=args.model)
    manager = guarded_manager(model_settings, budget)
    async with open_search(IndexSettings.model_validate_json(Path(args.index_config).read_text()),
                           sessions, args.reranker_path, manager=manager) as search:
        service = AnswerService(sessions, manager, search, answer_manager=manager)
        if args.no_summary:
            service.memory = MemoryService(sessions, None)
        async with sessions.begin() as session:
            user = (await session.execute(select(User).where(User.username == 's05-eval'))).scalar_one_or_none()
            if user is None:
                user = User(username='s05-eval', password='x', phone='0'); session.add(user); await session.flush()
            user_id = user.id
            token = await user_crud.create_token(session, user_id)
        fd = os.open(args.output, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        out = os.fdopen(fd, 'w', encoding='utf-8'); os.fchmod(out.fileno(), 0o600)
        try:
            for case in cases:
                conversation = await store.create(user_id, f'mvp-{case.id}'[:200], args.model)
                record = {'id': case.id, 'scheme': 'multi_no_summary' if args.no_summary else 'multi',
                          'dataset_sha256': args.sha256, 'turns': []}
                started = perf_counter()
                for index, turn in enumerate(case.turns, 1):
                    try:
                        result = await service.answer(token, conversation, {'question': turn.question})
                        record['turns'].append({'turn': index, 'status': result.get('status'),
                                                'answer': result.get('answer'),
                                                'answer_version_id': result.get('answer_version_id'),
                                                'memory_status': result.get('memory_status')})
                    except Exception as error:
                        record['turns'].append({'turn': index, 'status': 'error',
                                                'error': type(error).__name__,
                                                'code': getattr(error, 'code', None)})
                record['status'] = 'ok' if all(t.get('status') in {'complete', 'partial', 'insufficient'} for t in record['turns']) else 'error'
                record['elapsed_seconds'] = perf_counter() - started
                out.write(json.dumps(record, ensure_ascii=False) + '\n'); out.flush()
                print(json.dumps({'id': case.id, 'status': record['status'],
                                  'turns': [t.get('status') for t in record['turns']]}, ensure_ascii=False), flush=True)
        finally:
            out.close(); budget.close(); await client.aclose(); await engine.dispose()
    print(json.dumps({'calls': budget.calls, 'reserved': str(budget.reserved), 'stopped': budget.stopped}))

asyncio.run(main())
