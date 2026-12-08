"""S05 首批真实评估执行入口。

必须显式传入三项操作员确认（C65、人工核验、费用授权）与冻结数据集 SHA-256；
本脚本不证明任何授权或核验实际发生。所有模型调用经过 CallBudget 预留与计数，
RAGAS 仅使用受控 Bridge，不直接连接供应商。
"""
import argparse
import asyncio
import hashlib
import json
import os
import sys
from pathlib import Path

BACKEND = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(BACKEND))

RAGAS_SITE = os.environ.get('EVAL_RAGAS_SITE_PACKAGES')


def parse_args():
    parser = argparse.ArgumentParser(description='S05 first-batch controlled evaluation')
    parser.add_argument('--cases', required=True)
    parser.add_argument('--sha256', required=True)
    parser.add_argument('--output', required=True)
    parser.add_argument('--journal-dir', required=True)
    parser.add_argument('--database', required=True, help='isolated evaluation database name')
    parser.add_argument('--index-config', required=True)
    parser.add_argument('--reranker-path', help='Deprecated: use reranker_path in index JSON')
    parser.add_argument('--redis-namespace', default='s05eval:admission')
    parser.add_argument('--answer-model', required=True)
    parser.add_argument('--judge-model', required=True)
    parser.add_argument('--judge-kind', default='ragas_faithfulness',
                        choices=['ragas_faithfulness', 'basic', 'multi_metric', 'none'])
    parser.add_argument('--answer-max-calls', type=int, default=7)
    parser.add_argument('--judge-max-calls', type=int, default=14)
    parser.add_argument('--answer-max-cost', default='0.01')
    parser.add_argument('--judge-max-cost', default='0.04')
    parser.add_argument('--answer-input-price', default='0.05')
    parser.add_argument('--answer-output-price', default='0.15')
    parser.add_argument('--judge-input-price', default='0.10')
    parser.add_argument('--judge-output-price', default='0.30')
    parser.add_argument('--input-reserve', type=int, default=8192)
    parser.add_argument('--output-reserve', type=int, default=2048)
    parser.add_argument('--judge-timeout', type=int, default=120)
    parser.add_argument('--timeout-seconds', type=int, default=180)
    parser.add_argument('--scheme', default='answer',
                        choices=['answer', 'dense', 'bm25', 'hybrid', 'hybrid_rerank'])
    parser.add_argument('--c65-confirmed', action='store_true')
    parser.add_argument('--human-review-confirmed', action='store_true')
    parser.add_argument('--cost-authorized', action='store_true')
    parser.add_argument('--fake-model', action='store_true', help='offline dry run; never contacts a provider')
    parser.add_argument('--skip-from', help='previous results; ids with status ok are skipped')
    return parser.parse_args()


def install_fake_model():
    """Patch the guarded factory so no provider is contacted; dry runs only."""
    from contextlib import asynccontextmanager
    from langchain_core.messages import AIMessage
    import evaluation.budget_guard as guard

    class FakeModel:
        def __init__(self):
            self.schema = None

        def with_structured_output(self, schema, **kwargs):
            self.schema = schema
            return self

        async def ainvoke(self, prompt):
            schema = self.schema
            name = schema.__name__
            if name == 'AnswerDraft':
                parsed = schema(status='complete', answer='离线干跑回答 [E1]')
            elif name == 'JudgeDecision':
                parsed = schema(supported=True, reason='离线干跑')
            elif name == 'StatementGeneratorOutput':
                parsed = schema(statements=['离线干跑陈述'])
            elif name == 'NLIStatementOutput':
                parsed = schema(statements=[{'statement': '离线干跑陈述', 'reason': '离线干跑证据', 'verdict': 1}])
            else:
                raise RuntimeError(f'unexpected offline schema {name}')
            return {'parsed': parsed,
                    'raw': AIMessage(content='offline', usage_metadata={
                        'input_tokens': 20, 'output_tokens': 10, 'total_tokens': 30})}

    @asynccontextmanager
    async def fake_factory(spec, policy):
        yield FakeModel()

    original = guard.guarded_manager

    def patched(settings, budget, *, factory=fake_factory):
        return original(settings, budget, factory=factory)

    guard.guarded_manager = patched


async def main():
    args = parse_args()
    if not (args.c65_confirmed and args.human_review_confirmed and args.cost_authorized):
        raise SystemExit('explicit C65, human review and cost authorization flags are required')
    os.environ['RAGAS_DO_NOT_TRACK'] = 'true'
    os.environ['LANGSMITH_TRACING'] = 'false'
    if RAGAS_SITE:
        sys.path.append(RAGAS_SITE)
    if args.fake_model:
        install_fake_model()

    from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine
    import redis.asyncio as redis
    from config.cache_conf import REDIS_HOST, REDIS_PORT, REDIS_DB
    from config.db_conf import async_engine
    from config.index_conf import IndexSettings
    from config.llm_conf import load_model_settings
    from crud import users as user_crud
    from models.users import User
    from services.chat.execution import ChatExecution
    from services.chat.limits import ChatLimiter
    from services.chat.requests import RequestStore
    from services.conversations.store import ConversationStore
    from services.rag.generation import answer_model_settings
    from services.rag.search import open_search
    from evaluation.budget_guard import CallBudget
    from evaluation.executor import AnswerAdapter, SearchAdapter, execute

    skip = set()
    if args.skip_from:
        for line in Path(args.skip_from).read_text(encoding='utf-8').splitlines():
            if line.strip():
                row = json.loads(line)
                if row.get('status') == 'ok':
                    skip.add(row['id'])
    engine = create_async_engine(async_engine.url.set(database=args.database))
    sessions = async_sessionmaker(engine, expire_on_commit=False)
    client = redis.Redis(host=REDIS_HOST, port=REDIS_PORT, db=REDIS_DB, decode_responses=True)
    namespace = args.redis_namespace + (':dryrun' if args.fake_model else '')
    limiter = ChatLimiter(client, namespace=namespace)
    execution = ChatExecution(RequestStore(sessions), limiter)
    store = ConversationStore(sessions)
    settings = load_model_settings()
    config = IndexSettings.model_validate_json(Path(args.index_config).read_text(encoding='utf-8'))
    journal_dir = Path(args.journal_dir)
    journal_dir.mkdir(parents=True, exist_ok=True)

    async with sessions.begin() as session:
        from sqlalchemy import select
        user = (await session.execute(select(User).where(User.username == 's05-eval'))).scalar_one_or_none()
        if user is None:
            user = User(username='s05-eval', password='x', phone='0')
            session.add(user)
            await session.flush()
        user_id = user.id
        token = await user_crud.create_token(session, user_id)

    answer_settings = answer_model_settings(settings, model_id=args.answer_model, output_tokens=args.output_reserve,
                                            declared_provider_max_output=65536)
    judge_settings = answer_model_settings(settings, model_id=args.judge_model, output_tokens=args.output_reserve,
                                           declared_provider_max_output=65536)
    answer_budget = CallBudget(journal_dir / 'answer-journal.jsonl', max_calls=args.answer_max_calls,
                               max_cost=args.answer_max_cost, input_price=args.answer_input_price,
                               output_price=args.answer_output_price, input_reserve=args.input_reserve,
                               output_reserve=args.output_reserve, model_id=args.answer_model)
    judge_budget = None
    if args.scheme == 'answer' and args.judge_kind != 'none':
        judge_budget = CallBudget(journal_dir / 'judge-journal.jsonl', max_calls=args.judge_max_calls,
                                  max_cost=args.judge_max_cost, input_price=args.judge_input_price,
                                  output_price=args.judge_output_price, input_reserve=args.input_reserve,
                                  output_reserve=args.output_reserve, model_id=args.judge_model)
    try:
        async with open_search(config, sessions, args.reranker_path) as search:
            if args.scheme == 'answer':
                async def conversation_for(case):
                    return await store.create(user_id, f'eval-{case.id}'[:200], args.answer_model)

                adapter = AnswerAdapter(sessions, search, answer_settings, answer_budget, execution,
                                        user_id=user_id, authorization=token, conversation_for=conversation_for,
                                        judge_enabled=judge_budget is not None, judge_timeout=args.judge_timeout,
                                        judge_settings=judge_settings if judge_budget else None,
                                        judge_budget=judge_budget,
                                        judge_kind=args.judge_kind if args.judge_kind != 'none' else 'basic')
            else:
                from datetime import datetime, timezone
                adapter = SearchAdapter(search, now=datetime.now(timezone.utc), mode=args.scheme)
            cases_path = args.cases
            sha = args.sha256
            if skip:
                rows = [json.loads(line) for line in Path(args.cases).read_text(encoding='utf-8').splitlines()
                        if line.strip()]
                keep = [row for row in rows if row['id'] not in skip]
                if not keep:
                    print(json.dumps({'rows': 0, 'statuses': {}, 'skipped': len(skip)}))
                    return
                todo = Path(args.output).with_suffix('.todo.jsonl')
                todo.write_text('\n'.join(json.dumps(row, ensure_ascii=False) for row in keep) + '\n',
                                encoding='utf-8')
                cases_path = str(todo)
                sha = hashlib.sha256(todo.read_bytes()).hexdigest()
            await execute(cases_path, args.output, expected_sha256=sha, adapter=adapter,
                          scheme=args.scheme, c65_confirmed=True, human_review_confirmed=True,
                          cost_authorized=True, timeout_seconds=args.timeout_seconds)
    finally:
        answer_budget.close()
        if judge_budget is not None:
            judge_budget.close()
        await client.aclose()
        await engine.dispose()
    rows = [json.loads(line) for line in Path(args.output).read_text(encoding='utf-8').splitlines() if line.strip()]
    summary = {'rows': len(rows), 'statuses': {}, 'answer_calls': answer_budget.calls,
               'judge_calls': judge_budget.calls if judge_budget is not None else 0,
               'answer_reserved_cost': str(answer_budget.reserved),
               'judge_reserved_cost': str(judge_budget.reserved) if judge_budget is not None else '0'}
    for row in rows:
        key = row.get('status') if row.get('status') != 'ok' else f"ok:{row.get('answer_status') or row.get('strategy')}"
        summary['statuses'][key] = summary['statuses'].get(key, 0) + 1
    print(json.dumps(summary, ensure_ascii=False))


asyncio.run(main())
