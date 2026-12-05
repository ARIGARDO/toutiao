"""Recompute results from offline JSONL; never sends requests or certifies a dataset."""
import argparse
import json
from pathlib import Path
from .dataset import validate_dataset
from .metrics import ranking_metrics


def evaluate(cases, predictions, *, k_values=(5,20,30), require_verified=True):
    if (not isinstance(k_values,(tuple,list)) or not k_values or
            any(type(k) is not int or k<=0 for k in k_values) or len(set(k_values))!=len(k_values)):
        raise ValueError('k values must be unique positive integers')
    cases=validate_dataset(cases,require_verified=require_verified)
    if not isinstance(predictions,list): raise ValueError('predictions must be a list')
    by_id={}
    for row in predictions:
        if not isinstance(row,dict) or not isinstance(row.get('id'),str) or row['id'] in by_id:
            raise ValueError('invalid or duplicate prediction')
        if row.get('status') not in {'ok','error','timeout'}: raise ValueError('invalid prediction status')
        by_id[row['id']]=row
    if set(by_id)-{case.id for case in cases}: raise ValueError('unknown prediction id')
    results=[]
    for case in cases:
        prediction=by_id.get(case.id)
        if prediction is None or prediction['status']!='ok':
            results.append({'id':case.id,'status':'missing' if prediction is None else prediction['status']})
            continue
        docs=prediction.get('news_ids'); spans=prediction.get('evidence_ids')
        if not isinstance(docs,list) or any(type(x) is not int or x<=0 for x in docs):
            raise ValueError('news_ids must be positive integers')
        if not isinstance(spans,list): raise ValueError('evidence_ids must be a list')
        evidence={x.evidence_id:x.grade for x in case.evidence}
        depth=prediction.get('retrieval_depth')
        if depth is not None and (type(depth) is not int or depth<=0):
            raise ValueError('invalid retrieval depth')
        def metric(values,labels,k):
            if depth is None:
                return {'status':'unknown_retrieval_depth','k':k}
            if depth is not None and k>depth:
                return {'status':'unsupported_retrieval_depth','k':k,'retrieval_depth':depth}
            return ranking_metrics(values,labels,k)
        news={}
        for item in case.evidence:
            key=str(item.news_id); news[key]=max(news.get(key,0),item.grade)
        results.append({'id':case.id,'status':'ok','answerable':case.answerable,
                        'news':{str(k):metric([str(x) for x in docs],news,k) for k in k_values},
                        'evidence':{str(k):metric(spans,evidence,k) for k in k_values}})
    return results


def jsonl(path):
    with Path(path).open(encoding='utf-8') as f:
        return [json.loads(line) for line in f if line.strip()]


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--cases',required=True); parser.add_argument('--predictions',required=True)
    parser.add_argument('--output',required=True)
    args=parser.parse_args()
    rows=evaluate(jsonl(args.cases),jsonl(args.predictions))
    with Path(args.output).open('x',encoding='utf-8') as f:
        for row in rows: f.write(json.dumps(row,ensure_ascii=False,allow_nan=False)+'\n')

if __name__=='__main__': main()
