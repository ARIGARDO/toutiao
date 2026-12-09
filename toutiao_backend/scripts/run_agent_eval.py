"""S07 Agent 专项评估执行器（单方法单批次账本，不自动重试）。"""
import argparse, asyncio, json, os, re, sys
from pathlib import Path
from time import perf_counter
from uuid import uuid4
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine
from config.db_conf import async_engine
from config.index_conf import IndexSettings
from config.llm_conf import load_model_settings
from crud import users as user_crud
from models.news import News
from models.users import User
from services.agent.service import AgentService
from services.conversations.store import ConversationStore
from services.indexing.source import NewsSource
from services.rag.generation import answer_model_settings
from services.rag.search import open_search
from evaluation.budget_guard import CallBudget, guarded_manager


def args_parse():
    p = argparse.ArgumentParser()
    p.add_argument('--model', required=True)
    p.add_argument('--input-price', required=True)
    p.add_argument('--output-price', required=True)
    p.add_argument('--cases', required=True); p.add_argument('--sha256', required=True)
    p.add_argument('--method', required=True, choices=['advanced_rag', 'react_no_router', 'router_react'])
    p.add_argument('--database', required=True); p.add_argument('--index-config', required=True)
    p.add_argument('--reranker-path', help='Deprecated: use reranker_path in index JSON'); p.add_argument('--journal', required=True)
    p.add_argument('--output', required=True); p.add_argument('--max-calls', type=int, default=180)
    p.add_argument('--max-cost', default='0.20'); p.add_argument('--limit', type=int)
    p.add_argument('--skip-from')
    p.add_argument('--sleep', type=float, default=0.0)
    p.add_argument('--step-delay', type=float, default=0.0)
    p.add_argument('--c65-confirmed', action='store_true'); p.add_argument('--human-review-confirmed', action='store_true')
    p.add_argument('--cost-authorized', action='store_true')
    return p.parse_args()


def key_facts(text):
    parts = [p for p in re.split(r'[；;]', (text or '').rstrip('。')) if p]
    return [p.replace('分别', '').strip() for p in parts]


def fact_hit(answer, reference):
    if not answer or not reference:
        return False
    for part in key_facts(reference):
        if part in answer:
            continue
        nums = re.findall(r'\d+(?:\.\d+)?', part)
        if nums and all(n in answer for n in nums):
            continue
        core = re.sub(r'[，,。；;：:（）()]', '', part)[:10]
        if core and core in answer:
            continue
        return False
    return True


async def main():
    args = args_parse()
    if not (args.c65_confirmed and args.human_review_confirmed and args.cost_authorized):
        raise SystemExit('confirmations required')
    source_bytes = Path(args.cases).read_bytes()
    import hashlib
    if hashlib.sha256(source_bytes).hexdigest() != args.sha256:
        raise SystemExit('dataset digest mismatch')
    cases = [json.loads(l) for l in source_bytes.decode().splitlines() if l.strip()]
    if args.skip_from:
        done = set()
        for line in Path(args.skip_from).read_text(encoding='utf-8').splitlines():
            if line.strip():
                row = json.loads(line)
                if row.get('status') not in {'service_error', 'exception', 'skipped'}:
                    done.add(row['id'])
        cases = [c for c in cases if c['id'] not in done]
    if args.limit:
        cases = cases[:args.limit]
    engine = create_async_engine(async_engine.url.set(database=args.database))
    sessions = async_sessionmaker(engine, expire_on_commit=False)
    settings = load_model_settings()
    model_id = settings.select(args.model).id
    model_settings = answer_model_settings(settings, model_id=model_id, output_tokens=2048,
                                           declared_provider_max_output=65536)
    budget = CallBudget(args.journal, max_calls=args.max_calls, max_cost=args.max_cost,
                        input_price=args.input_price, output_price=args.output_price, input_reserve=8192,
                        output_reserve=2048, model_id=model_id)
    manager = guarded_manager(model_settings, budget)
    config = IndexSettings.model_validate_json(Path(args.index_config).read_text())
    force = {'advanced_rag': 'rag', 'react_no_router': 'agent', 'router_react': None}[args.method]
    results = []
    async with open_search(config, sessions, args.reranker_path, manager=manager) as search:
        source = NewsSource(sessions, legacy_manifest=json.loads(config.legacy_manifest.read_text())
                            if config.legacy_manifest else None)
        service = AgentService(sessions, manager, search, source, model_id=model_id,
                               agent_step_delay=args.step_delay)
        async with sessions.begin() as session:
            user = (await session.execute(select(User).where(User.username == 's07-eval'))).scalar_one_or_none()
            if user is None:
                user = User(username='s07-eval', password='x', phone=str(300000 + uuid4().int % 600000))
                session.add(user); await session.flush()
            user_id, token = user.id, await user_crud.create_token(session, user.id)
        # stats expectations
        async with sessions() as session:
            count = int(await session.scalar(select(func.count(News.id))) or 0)
            views = int(await session.scalar(select(func.coalesce(func.sum(News.views), 0))) or 0)
            march = int(await session.scalar(select(func.count(News.id)).where(
                News.publish_time >= '2024-03-01', News.publish_time < '2024-04-01')) or 0)
        stats_expected = {'s07-31': str(count), 's07-32': 'category_id', 's07-33': str(views),
                          's07-34': 'month', 's07-35': str(march)}
        for case in cases:
            if budget.calls >= args.max_calls:
                results.append({'id': case['id'], 'status': 'skipped', 'reason': 'call_budget_exhausted'})
                continue
            conversation = await ConversationStore(sessions).create(user_id, f"s07-{case['id']}", model_id)
            started = perf_counter()
            try:
                result = await service.answer(token, conversation, {'question': case['question'],
                                                                    'mode': 'auto'},
                                              force_route=force)
            except Exception as error:
                result = {'status': 'exception', 'error': type(error).__name__,
                          'code': getattr(error, 'code', None)}
            answer = result.get('answer') or ''
            status = result.get('status')
            if not case['answerable']:
                success = status == 'insufficient' or any(k in answer for k in ('未披露', '未提供', '无法确定', '没有披露'))
            elif case['category'] == 'stats':
                success = status == 'complete' and stats_expected[case['id']] in answer
            else:
                success = fact_hit(answer, case['reference_answer'])
            used = [t.get('tool') for t in (result.get('tool_trace') or [])]
            expected = case.get('expected_tools') or []
            tool_ok = None if force == 'rag' else all(t in used for t in expected)
            invalid = sum(1 for t in (result.get('tool_trace') or []) if t.get('status') in {'rejected', 'error'})
            results.append({'id': case['id'], 'category': case['category'], 'method': args.method,
                            'status': status, 'answer': answer[:600],
                            'citations': len(result.get('citations') or []),
                            'tool_trace': result.get('tool_trace'), 'used_tools': used,
                            'tool_selection_ok': tool_ok, 'invalid_calls': invalid,
                            'success': bool(success), 'route': result.get('route'),
                            'route_reason': result.get('route_reason'),
                            'termination_ok': (status in {'complete', 'partial'}) if case['answerable'] else status == 'insufficient',
                            'budget': result.get('budget'), 'elapsed': round(perf_counter() - started, 2),
                            'error': result.get('error')})
            print(json.dumps({'id': case['id'], 'status': status, 'success': bool(success),
                              'route': result.get('route'), 'tools': used}, ensure_ascii=False), flush=True)
            if args.sleep:
                await asyncio.sleep(args.sleep)
    Path(args.output).write_text('\n'.join(json.dumps(r, ensure_ascii=False) for r in results) + '\n', encoding='utf-8')
    os.chmod(args.output, 0o600)
    summary = {'method': args.method, 'tasks': len(results),
               'success': sum(1 for r in results if r.get('success')),
               'tool_ok': sum(1 for r in results if r.get('tool_selection_ok') is True),
               'invalid_calls': sum(r.get('invalid_calls', 0) for r in results),
               'calls': budget.calls, 'reserved': str(budget.reserved), 'stopped': budget.stopped}
    print(json.dumps(summary, ensure_ascii=False))
    budget.close(); await engine.dispose()

if __name__ == '__main__':
    asyncio.run(main())
