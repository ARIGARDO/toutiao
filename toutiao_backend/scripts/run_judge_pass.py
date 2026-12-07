"""对已持久化的评估回答执行受控语义评审（RAGAS 忠实度或结构化 Judge）。

只读取冻结数据集与已提交的回答版本，不重新生成回答；每次模型调用经过 CallBudget，
并在与 ChatExecution 相同的 Redis 准入、租约与截止保护下运行。
"""
import argparse
import asyncio
import json
import os
import sys
from pathlib import Path
from time import perf_counter

BACKEND = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(BACKEND))

RAGAS_SITE = os.environ.get('EVAL_RAGAS_SITE_PACKAGES')


def parse_args():
    parser = argparse.ArgumentParser(description='S05 controlled judge pass over stored answers')
    parser.add_argument('--cases', required=True)
    parser.add_argument('--sha256', required=True)
    parser.add_argument('--answer-results', required=True)
    parser.add_argument('--output', required=True)
    parser.add_argument('--journal', required=True)
    parser.add_argument('--database', required=True)
    parser.add_argument('--redis-namespace', default='s05eval:judge')
    parser.add_argument('--judge-model', default='agnes-flash')
    parser.add_argument('--judge-kind', default='ragas_faithfulness', choices=['ragas_faithfulness', 'basic', 'multi_metric'])
    parser.add_argument('--judge-max-calls', type=int, default=12)
    parser.add_argument('--judge-max-cost', default='0.04')
    parser.add_argument('--judge-input-price', default='0.05')
    parser.add_argument('--judge-output-price', default='0.15')
    parser.add_argument('--input-reserve', type=int, default=8192)
    parser.add_argument('--output-reserve', type=int, default=6144)
    parser.add_argument('--judge-timeout', type=int, default=120)
    parser.add_argument('--attempt', default='1', help='unique idempotency suffix for repeated judge passes')
    parser.add_argument('--skip-from', help='previous judge results; ids already scored ok are skipped')
    parser.add_argument('--c65-confirmed', action='store_true')
    parser.add_argument('--human-review-confirmed', action='store_true')
    parser.add_argument('--cost-authorized', action='store_true')
    return parser.parse_args()


async def main():
    args = parse_args()
    if not (args.c65_confirmed and args.human_review_confirmed and args.cost_authorized):
        raise SystemExit('explicit C65, human review and cost authorization flags are required')
    os.environ['RAGAS_DO_NOT_TRACK'] = 'true'
    os.environ['LANGSMITH_TRACING'] = 'false'
    if RAGAS_SITE:
        sys.path.append(RAGAS_SITE)

    import html
    from sqlalchemy import select
    from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine
    import redis.asyncio as redis
    from config.cache_conf import REDIS_HOST, REDIS_PORT, REDIS_DB
    from config.db_conf import async_engine
    from config.llm_conf import load_model_settings
    from models.conversation import AnswerVersion, ChatMessage, CitationSnapshot, Conversation
    from services.chat.execution import ChatExecution
    from services.chat.limits import ChatLimiter
    from services.chat.requests import RequestStore
    from services.rag.generation import answer_model_settings
    from evaluation.budget_guard import CallBudget, guarded_manager
    from evaluation.dataset import validate_dataset
    from evaluation.executor import read_frozen

    source = read_frozen(args.cases, args.sha256)
    cases = {case.id: case for case in validate_dataset(
        [json.loads(line) for line in source.decode('utf-8').splitlines() if line.strip()], require_verified=True)}
    scored = set()
    if args.skip_from:
        for line in Path(args.skip_from).read_text(encoding='utf-8').splitlines():
            if line.strip():
                previous = json.loads(line)
                if previous.get('status') == 'ok':
                    scored.add(previous['id'])
    answers = {}
    for line in Path(args.answer_results).read_text(encoding='utf-8').splitlines():
        if line.strip():
            row = json.loads(line)
            answers[row['id']] = row

    engine = create_async_engine(async_engine.url.set(database=args.database))
    sessions = async_sessionmaker(engine, expire_on_commit=False)
    client = redis.Redis(host=REDIS_HOST, port=REDIS_PORT, db=REDIS_DB, decode_responses=True)
    limiter = ChatLimiter(client, namespace=args.redis_namespace)
    execution = ChatExecution(RequestStore(sessions), limiter)
    settings = load_model_settings()
    judge_settings = answer_model_settings(settings, model_id=args.judge_model, output_tokens=args.output_reserve,
                                           declared_provider_max_output=65536)
    budget = CallBudget(args.journal, max_calls=args.judge_max_calls, max_cost=args.judge_max_cost,
                        input_price=args.judge_input_price, output_price=args.judge_output_price,
                        input_reserve=args.input_reserve, output_reserve=args.output_reserve,
                        model_id=args.judge_model)
    manager = guarded_manager(judge_settings, budget)
    fd = os.open(args.output, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    out = os.fdopen(fd, 'w', encoding='utf-8')
    os.fchmod(out.fileno(), 0o600)

    async def snapshot(version_id):
        async with sessions() as session:
            version = (await session.execute(select(AnswerVersion).join(ChatMessage,
                AnswerVersion.message_id == ChatMessage.id).join(Conversation,
                ChatMessage.conversation_id == Conversation.id).where(AnswerVersion.id == version_id,
                AnswerVersion.status == 'completed'))).scalar_one_or_none()
            if version is None:
                raise LookupError('answer snapshot unavailable')
            citations = (await session.execute(select(CitationSnapshot).where(
                CitationSnapshot.answer_version_id == version_id).order_by(CitationSnapshot.label))).scalars().all()
            return version.content, [{'label': item.label, 'text': item.text} for item in citations], version.message_id

    try:
        for case_id, case in cases.items():
            row = answers.get(case_id)
            started = perf_counter()
            record = {'id': case_id, 'scheme': 'judge', 'judge_kind': args.judge_kind,
                      'judge_model': args.judge_model, 'dataset_sha256': args.sha256}
            try:
                read_frozen(args.cases, args.sha256)
            except (OSError, ValueError):
                out.write(json.dumps({**record, 'status': 'dataset_changed'}) + '\n')
                out.flush()
                raise
            if case_id in scored:
                record.update(status='skipped', reason='already_scored')
            elif row is None or row.get('status') != 'ok' or not row.get('answer_version_id'):
                record.update(status='skipped', reason='no_stored_answer')
            else:
                version_id = row['answer_version_id']
                try:
                    answer, citation_rows, message_id = await snapshot(version_id)
                    contexts = [item['text'] for item in citation_rows]
                    if not contexts:
                        record.update(status='skipped', reason='no_citation_context')
                    else:
                        from models.conversation import Conversation as ConversationModel
                        async with sessions() as session:
                            conversation_id = (await session.execute(select(ChatMessage.conversation_id).where(
                                ChatMessage.id == message_id))).scalar_one()
                            user_id = (await session.execute(select(ConversationModel.user_id).where(
                                ConversationModel.id == conversation_id))).scalar_one()
                        record['answer_version_id'] = version_id
                        key = f'judge-{args.attempt}-' + version_id
                        score = {'value': None, 'supported': None, 'status': 'not_requested'}

                        async def operation(request_id, capability):
                            if args.judge_kind == 'ragas_faithfulness':
                                from evaluation.ragas_faithfulness import _faithfulness_admitted
                                value = await asyncio.wait_for(_faithfulness_admitted(
                                    manager=manager, capability=capability, question=case.question,
                                    response=html.unescape(answer), contexts=contexts,
                                    model_id=args.judge_model), timeout=args.judge_timeout)
                                score.update(status='ok', value=value)
                            elif args.judge_kind == 'multi_metric':
                                from evaluation.judge_metrics import MeteredMultiMetricJudge
                                scores = await asyncio.wait_for(MeteredMultiMetricJudge(manager).score(
                                    question=case.question, response=html.unescape(answer),
                                    reference_answer=case.reference_answer or '', contexts=contexts,
                                    citations=[item['label'] for item in citation_rows],
                                    c65_confirmed=True, human_review_confirmed=True, cost_authorized=True,
                                    limiter=limiter, admission=capability, model_id=args.judge_model),
                                    timeout=args.judge_timeout)
                                score.update(status='ok', metrics=scores.model_dump())
                            else:
                                from evaluation.judge import MeteredJudge
                                decision = await asyncio.wait_for(MeteredJudge(manager).score(
                                    question=case.question, response=html.unescape(answer), contexts=contexts,
                                    c65_confirmed=True, human_review_confirmed=True, cost_authorized=True,
                                    limiter=limiter, admission=capability, model_id=args.judge_model),
                                    timeout=args.judge_timeout)
                                score.update(status='ok', supported=decision.supported)
                            # 复用会话存储的完成路径，把评审请求绑定到既有回答版本。
                            from services.conversations.store import ConversationStore
                            async with sessions.begin() as session:
                                await ConversationStore._complete_request(session, user_id, conversation_id,
                                                                         request_id, version_id)
                            return {'status': 'ok'}

                        result = await execution.run(user_id, conversation_id, key, {'question': case.question},
                                                     operation, with_admission=True,
                                                     with_capability=args.judge_kind == 'ragas_faithfulness')
                        if result.get('duplicate'):
                            record.update(status='error', reason='duplicate_request')
                        else:
                            record.update(status='ok' if score['status'] == 'ok' else 'error',
                                          judge_status=score['status'], judge_score=score['value'],
                                          judge_supported=score['supported'], judge_metrics=score.get('metrics'))
                except TimeoutError:
                    record.update(status='error', reason='judge_timeout')
                except Exception as error:
                    chain = []
                    for name in ('__cause__', '__context__'):
                        chained = getattr(error, name, None)
                        if chained is not None:
                            chain.append(type(chained).__name__)
                    record.update(status='error', reason='judge_failed',
                                  error_type=type(error).__name__, error_code=getattr(error, 'code', None),
                                  error_chain=chain)
            record['elapsed_seconds'] = perf_counter() - started
            try:
                read_frozen(args.cases, args.sha256)
            except (OSError, ValueError):
                out.write(json.dumps({**record, 'status': 'dataset_changed'}) + '\n')
                out.flush()
                raise ValueError('frozen dataset changed during execution') from None
            out.write(json.dumps(record, ensure_ascii=False, allow_nan=False) + '\n')
            out.flush()
            print(json.dumps({'id': case_id, 'status': record['status'],
                              'judge_status': record.get('judge_status'),
                              'judge_score': record.get('judge_score')}, ensure_ascii=False), flush=True)
    finally:
        out.close()
        budget.close()
        await client.aclose()
        await engine.dispose()
    print(json.dumps({'judge_calls': budget.calls, 'judge_reserved_cost': str(budget.reserved),
                      'stopped': budget.stopped}, ensure_ascii=False))


asyncio.run(main())
