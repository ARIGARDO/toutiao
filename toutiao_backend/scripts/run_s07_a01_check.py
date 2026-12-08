"""S06-A01 遗留补验：真实双检索与 R-01 自动升级（单批次预算）。"""
import argparse, asyncio, json, sys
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


async def main():
    p = argparse.ArgumentParser()
    p.add_argument('--model', required=True)
    p.add_argument('--input-price', required=True)
    p.add_argument('--output-price', required=True)
    p.add_argument('--database', required=True); p.add_argument('--index-config', required=True)
    p.add_argument('--reranker-path', help='Deprecated: use reranker_path in index JSON'); p.add_argument('--journal', required=True)
    p.add_argument('--output', required=True); p.add_argument('--max-calls', type=int, default=10)
    p.add_argument('--max-cost', default='0.02')
    p.add_argument('--task', choices=['double_search','r01_upgrade','r01_upgrade2','r01_upgrade3','r01_upgrade4'])
    p.add_argument('--step-delay', type=float, default=0.0)
    p.add_argument('--c65-confirmed', action='store_true'); p.add_argument('--human-review-confirmed', action='store_true')
    p.add_argument('--cost-authorized', action='store_true')
    args = p.parse_args()
    if not (args.c65_confirmed and args.human_review_confirmed and args.cost_authorized):
        raise SystemExit('confirmations required')
    engine = create_async_engine(async_engine.url.set(database=args.database))
    sessions = async_sessionmaker(engine, expire_on_commit=False)
    settings = load_model_settings()
    model_id = settings.select(args.model).id
    ms = answer_model_settings(settings, model_id=model_id, output_tokens=2048, declared_provider_max_output=65536)
    budget = CallBudget(args.journal, max_calls=args.max_calls, max_cost=args.max_cost,
                        input_price=args.input_price, output_price=args.output_price, input_reserve=8192,
                        output_reserve=2048, model_id=model_id)
    manager = guarded_manager(ms, budget)
    cfg = IndexSettings.model_validate_json(Path(args.index_config).read_text())
    report = {'tasks': []}
    async with open_search(cfg, sessions, args.reranker_path, manager=manager) as search:
        source = NewsSource(sessions, legacy_manifest=json.loads(cfg.legacy_manifest.read_text()))
        service = AgentService(sessions, manager, search, source, agent_step_delay=args.step_delay)
        async with sessions.begin() as session:
            user = (await session.execute(select(User).where(User.username == 's07-a01'))).scalar_one_or_none()
            if user is None:
                user = User(username='s07-a01', password='x', phone=str(500000 + uuid4().int % 400000))
                session.add(user); await session.flush()
            uid = user.id; token = await user_crud.create_token(session, uid)
        tasks = [
            ('double_search', '请分别检索大石峡水利枢纽的最大坝高和引汉济渭黄池沟配水枢纽的年调水量，并给出这两项数据。', 'agent'),
            ('r01_upgrade', '知识库中火星基地的总投资额是多少？', 'auto'),
            ('r01_upgrade2', '火星基地计划的投资详情有哪些？', 'auto'),
            ('r01_upgrade3', '火星基地计划的详情是什么？', 'auto'),
            ('r01_upgrade4', '大石峡和引汉济渭两个工程的关键数据详情有哪些？', 'auto'),
        ]
        if args.task:
            tasks = [t for t in tasks if t[0] == args.task]
        for name, question, mode in tasks:
            conv = await ConversationStore(sessions).create(uid, name, model_id)
            result = await service.answer(token, conv, {'question': question, 'mode': mode})
            report['tasks'].append({'name': name, 'status': result.get('status'),
                                    'route': result.get('route'), 'route_reason': result.get('route_reason'),
                                    'answer': result.get('answer'), 'citations': len(result.get('citations') or []),
                                    'tool_trace': result.get('tool_trace'), 'budget': result.get('budget')})
            print(json.dumps(report['tasks'][-1], ensure_ascii=False)[:500], flush=True)
    report['usage'] = {'calls': budget.calls, 'reserved': str(budget.reserved), 'stopped': budget.stopped}
    Path(args.output).write_text(json.dumps(report, ensure_ascii=False, indent=1), encoding='utf-8')
    print(json.dumps(report['usage'], ensure_ascii=False))
    budget.close(); await engine.dispose()

asyncio.run(main())
