"""S06 真实模型冒烟：同一批次预算内执行 Agent / RAG / 统计三条路径。"""
import argparse, asyncio, json, os, sys
from pathlib import Path
from uuid import uuid4
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from sqlalchemy import select
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine
from config.db_conf import async_engine
from config.index_conf import IndexSettings
from config.llm_conf import load_model_settings
from crud import users as user_crud
from models.users import User
from services.agent.service import AgentService
from services.conversations.store import ConversationStore
from services.indexing.source import NewsSource
from services.rag.generation import answer_model_settings
from services.rag.search import open_search
from evaluation.budget_guard import CallBudget, guarded_manager


def args_parse():
    p = argparse.ArgumentParser()
    p.add_argument('--database', required=True); p.add_argument('--index-config', required=True)
    p.add_argument('--reranker-path', help='Deprecated: use reranker_path in index JSON'); p.add_argument('--journal', required=True)
    p.add_argument('--output', required=True); p.add_argument('--model', required=True)
    p.add_argument('--max-calls', type=int, default=8); p.add_argument('--max-cost', default='0.02')
    p.add_argument('--question'); p.add_argument('--name', default='custom')
    p.add_argument('--c65-confirmed', action='store_true'); p.add_argument('--human-review-confirmed', action='store_true')
    p.add_argument('--cost-authorized', action='store_true')
    return p.parse_args()


TASKS = [
    ('agent_cross_news', '对比大石峡水利枢纽和引汉济渭黄池沟配水枢纽：最大坝高和每年调水量分别是多少？'),
    ('rag_simple', '通信技术试验卫星十一号由哪种火箭发射？'),
    ('stats_count', '知识库里一共有多少条新闻？'),
]


async def main():
    args = args_parse()
    if not (args.c65_confirmed and args.human_review_confirmed and args.cost_authorized):
        raise SystemExit('confirmations required')
    engine = create_async_engine(async_engine.url.set(database=args.database))
    sessions = async_sessionmaker(engine, expire_on_commit=False)
    settings = load_model_settings()
    model_settings = answer_model_settings(settings, model_id=args.model, output_tokens=2048,
                                           declared_provider_max_output=65536)
    budget = CallBudget(args.journal, max_calls=args.max_calls, max_cost=args.max_cost,
                        input_price='0.05', output_price='0.15', input_reserve=8192,
                        output_reserve=2048, model_id=args.model)
    manager = guarded_manager(model_settings, budget)
    config = IndexSettings.model_validate_json(Path(args.index_config).read_text(encoding='utf-8'))
    report = {'model': args.model, 'max_calls': args.max_calls, 'max_cost': args.max_cost, 'tasks': []}
    async with open_search(config, sessions, args.reranker_path, manager=manager) as search:
        source = NewsSource(sessions, legacy_manifest=json.loads(config.legacy_manifest.read_text())
                            if config.legacy_manifest else None)
        service = AgentService(sessions, manager, search, source, model_id=args.model)
        async with sessions.begin() as session:
            user = (await session.execute(select(User).where(User.username == 'agent-smoke'))).scalar_one_or_none()
            if user is None:
                user = User(username='agent-smoke', password='x', phone=str(200000 + uuid4().int % 700000))
                session.add(user); await session.flush()
            user_id, token = user.id, await user_crud.create_token(session, user.id)
        tasks = [(args.name, args.question)] if args.question else TASKS
        for name, question in tasks:
            if budget.calls >= args.max_calls:
                report['tasks'].append({'name': name, 'status': 'skipped', 'reason': 'call_budget_exhausted'})
                continue
            conversation = await ConversationStore(sessions).create(user_id, 'smoke-' + name, args.model)
            try:
                result = await service.answer(token, conversation, {'question': question, 'mode': 'auto'})
                report['tasks'].append({
                    'name': name, 'question': question, 'status': result.get('status'),
                    'route': result.get('route'), 'route_reason': result.get('route_reason'),
                    'answer': result.get('answer'),
                    'citations': [{'label': getattr(c, 'label', None), 'news_id': getattr(c, 'news_id', None),
                                   'title': getattr(c, 'title', None)} for c in (result.get('citations') or [])],
                    'tool_trace': result.get('tool_trace'), 'budget': result.get('budget'),
                    'statistics': result.get('statistics'), 'error': result.get('error')})
            except Exception as error:
                report['tasks'].append({'name': name, 'status': 'exception',
                                        'error': type(error).__name__,
                                        'code': getattr(error, 'code', None)})
            print(json.dumps(report['tasks'][-1], ensure_ascii=False)[:400], flush=True)
    report['usage'] = {'calls': budget.calls, 'reserved_cost': str(budget.reserved), 'stopped': budget.stopped}
    Path(args.output).write_text(json.dumps(report, ensure_ascii=False, indent=1), encoding='utf-8')
    os.chmod(args.output, 0o600)
    print(json.dumps(report['usage'], ensure_ascii=False))
    budget.close(); await engine.dispose()

asyncio.run(main())
