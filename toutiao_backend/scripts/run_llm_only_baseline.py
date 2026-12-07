"""C68 LLM Only 基线：不检索、不提供证据，仅用同一生成模型直接回答冻结题目。

只记录回答文本与实际 usage；不计算检索指标，也不做语义评审。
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

SYSTEM = ('你是新闻助手。请根据你自己的知识直接回答问题；不要编造来源或链接，'
          '无法确定时明确说明无法确定。')


def parse_args():
    parser = argparse.ArgumentParser(description='S05 LLM-only baseline')
    parser.add_argument('--cases', required=True)
    parser.add_argument('--sha256', required=True)
    parser.add_argument('--output', required=True)
    parser.add_argument('--journal', required=True)
    parser.add_argument('--model', default='agnes-flash')
    parser.add_argument('--max-calls', type=int, default=7)
    parser.add_argument('--max-cost', default='0.01')
    parser.add_argument('--input-price', default='0.05')
    parser.add_argument('--output-price', default='0.15')
    parser.add_argument('--input-reserve', type=int, default=8192)
    parser.add_argument('--output-reserve', type=int, default=2048)
    parser.add_argument('--skip-from', help='previous results with ok status are skipped')
    parser.add_argument('--c65-confirmed', action='store_true')
    parser.add_argument('--human-review-confirmed', action='store_true')
    parser.add_argument('--cost-authorized', action='store_true')
    return parser.parse_args()


async def main():
    args = parse_args()
    if not (args.c65_confirmed and args.human_review_confirmed and args.cost_authorized):
        raise SystemExit('explicit C65, human review and cost authorization flags are required')
    from config.llm_conf import load_model_settings
    from services.rag.generation import answer_model_settings
    from evaluation.budget_guard import CallBudget, guarded_manager
    from evaluation.dataset import validate_dataset
    from evaluation.executor import read_frozen

    source = read_frozen(args.cases, args.sha256)
    cases = validate_dataset([json.loads(line) for line in source.decode('utf-8').splitlines() if line.strip()],
                            require_verified=True)
    skip = set()
    if args.skip_from:
        for line in Path(args.skip_from).read_text(encoding='utf-8').splitlines():
            if line.strip():
                row = json.loads(line)
                if row.get('status') == 'ok':
                    skip.add(row['id'])
    cases = [case for case in cases if case.id not in skip]
    settings = load_model_settings()
    model_settings = answer_model_settings(settings, model_id=args.model, output_tokens=args.output_reserve,
                                           declared_provider_max_output=65536)
    budget = CallBudget(args.journal, max_calls=args.max_calls, max_cost=args.max_cost,
                        input_price=args.input_price, output_price=args.output_price,
                        input_reserve=args.input_reserve, output_reserve=args.output_reserve,
                        model_id=args.model)
    manager = guarded_manager(model_settings, budget)
    fd = os.open(args.output, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    out = os.fdopen(fd, 'w', encoding='utf-8')
    os.fchmod(out.fileno(), 0o600)
    try:
        for case in cases:
            started = perf_counter()
            record = {'id': case.id, 'scheme': 'llm_only', 'model': args.model,
                      'dataset_sha256': args.sha256}
            try:
                read_frozen(args.cases, args.sha256)
                generation = await manager.generate(
                    [{'role': 'system', 'content': SYSTEM}, {'role': 'user', 'content': case.question}],
                    model_id=args.model)
                record.update(status='ok', answer=generation.text, usage=generation.usage,
                              usage_source=generation.usage_source)
            except Exception as error:
                record.update(status='error', error_type=type(error).__name__,
                              error_code=getattr(error, 'code', None))
            record['elapsed_seconds'] = perf_counter() - started
            out.write(json.dumps(record, ensure_ascii=False, allow_nan=False) + '\n')
            out.flush()
            print(json.dumps({'id': case.id, 'status': record['status'],
                              'answer_chars': len(record.get('answer') or '')}, ensure_ascii=False), flush=True)
    finally:
        out.close()
        budget.close()
    print(json.dumps({'calls': budget.calls, 'reserved_cost': str(budget.reserved),
                      'stopped': budget.stopped}, ensure_ascii=False))


asyncio.run(main())
