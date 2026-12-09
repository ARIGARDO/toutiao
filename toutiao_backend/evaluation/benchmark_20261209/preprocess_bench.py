"""Offline synthetic preprocessing benchmark; no DB, vector store, or LLM calls."""
import argparse, json, math, platform, statistics, sys, time, tracemalloc
from pathlib import Path
from types import SimpleNamespace

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))
from transformers import AutoTokenizer
from services.rag.news_loader import project_news
from services.rag.chunking import Chunker


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('--tokenizer', required=True, help='local BGE tokenizer directory')
    parser.add_argument('--output', required=True, help='new output JSONL')
    parser.add_argument('--repeats', type=int, default=30)
    parser.add_argument('--warmups', type=int, default=3)
    args = parser.parse_args()
    if args.repeats < 1 or args.warmups < 0:
        parser.error('invalid repeat count')
    tokenizer = AutoTokenizer.from_pretrained(args.tokenizer, local_files_only=True)
    chunker = Chunker(tokenizer)
    sentence = '城市开展公共交通更新，新增线路改善居民出行。有关部门介绍项目实施进度。'
    raw = '<p>' + sentence * 12 + '</p>'
    row = SimpleNamespace(id=1, title='城市公共交通更新', content=raw, category_id=1, publish_time=None, author=None)
    with open(args.output, 'x', encoding='utf-8') as out:
        for size in (1, 5, 20):
            for iteration in range(-args.warmups, args.repeats):
                tracemalloc.start()
                start = time.perf_counter()
                try:
                    chunks = sum(len(chunker.split(project_news(row))) for _ in range(size))
                    elapsed = time.perf_counter() - start
                    peak = tracemalloc.get_traced_memory()[1]
                    record = dict(size=size, iteration=iteration, warmup=iteration < 0, status='ok', elapsed_ms=elapsed*1000, chunks=chunks, python_peak_bytes=peak)
                except Exception as exc:
                    record = dict(size=size, iteration=iteration, warmup=iteration < 0, status='error', elapsed_ms=(time.perf_counter()-start)*1000, error=type(exc).__name__)
                finally:
                    tracemalloc.stop()
                out.write(json.dumps(record, ensure_ascii=False)+'\n'); out.flush()
    print(json.dumps({'python':platform.python_version(),'platform':platform.platform(),'repeats':args.repeats,'warmups':args.warmups,'tokenizer': 'BAAI/bge-large-zh-v1.5 local tokenizer','input_chars_per_document':len(raw),'scales':[1,5,20]}, ensure_ascii=False))

if __name__ == '__main__': main()
