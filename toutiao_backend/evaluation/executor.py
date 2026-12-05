"""Explicitly gated asynchronous execution; adapters are supplied by the caller.

Assertions supplied by an operator do not independently prove approval, C65,
review or dataset freeze. This module never configures an external provider.
"""
import asyncio
import hashlib
import json
import math
import os
import re
from datetime import datetime
from pathlib import Path
from time import perf_counter
from .dataset import validate_dataset


def read_frozen(path, expected_digest):
    if not isinstance(expected_digest,str) or len(expected_digest)!=64 or any(c not in '0123456789abcdef' for c in expected_digest):
        raise ValueError('expected sha256 required')
    data=Path(path).read_bytes()
    if hashlib.sha256(data).hexdigest()!=expected_digest:
        raise ValueError('frozen dataset digest mismatch')
    return data


class SearchAdapter:
    """Wrap existing S03 SearchCoordinator, returning its actual maximum of five."""
    def __init__(self, coordinator, *, now, mode='hybrid_rerank'):
        if not isinstance(now,datetime) or now.utcoffset() is None:
            raise ValueError('timezone-aware reference time required')
        if mode not in {'dense','bm25','hybrid','hybrid_rerank'}:
            raise ValueError('invalid search mode')
        self.coordinator=coordinator; self.now=now; self.mode=mode

    async def __call__(self, case):
        result=await self.coordinator.search(case.question,now=self.now,mode=self.mode,top_k=5,rewrite=False)
        status=result.get('status')
        if status not in {'ok','no_evidence'}:
            return {'status':'error','reason':'search_unavailable'}
        versions={item.index_version for item in case.evidence}
        if versions and result.get('index_version') not in versions:
            return {'status':'error','reason':'index_version_unavailable_or_mismatch'}
        evidence=result.get('evidence')
        if not isinstance(evidence,list) or len(evidence)>5:
            raise ValueError('invalid S03 evidence')
        news=[]; ids=[]
        for item in evidence:
            identifier=item['id']; news_id=item['payload']['news_id']
            if not isinstance(identifier,str) or not identifier or type(news_id) is not int or news_id<=0:
                raise ValueError('invalid S03 evidence identifiers')
            ids.append(identifier); news.append(news_id)
        return {'status':'ok','news_ids':news,'evidence_ids':ids,'retrieval_depth':5,
                'index_version':result.get('index_version'),
                'strategy':result.get('strategy')}


class AnswerAdapter:
    """Disabled until request admission and durable state are integrated."""
    def __init__(self, service, *, authorization, conversation_for):
        if not isinstance(authorization,str) or not authorization.strip() or not callable(conversation_for):
            raise ValueError('authorization and conversation factory required')
        self.service=service; self.authorization=authorization; self.conversation_for=conversation_for

    async def __call__(self, case):
        raise PermissionError('answer evaluation is disabled until admission is integrated')


def safe_result(result, expected_index_version):
    """Accept only bounded retrieval identifiers and fixed operational enums."""
    if not isinstance(result,dict): raise ValueError('invalid adapter result')
    status=result.get('status')
    if status=='error':
        if set(result)!={'status','reason'} or result['reason'] not in {
            'search_unavailable','index_version_unavailable_or_mismatch','adapter_failed'}:
            raise ValueError('invalid error result')
        return dict(result)
    allowed={'status','news_ids','evidence_ids','retrieval_depth','index_version','strategy'}
    if status!='ok' or set(result)-allowed or not {'news_ids','evidence_ids','retrieval_depth','index_version'}<=result.keys():
        raise ValueError('invalid adapter result')
    news=result['news_ids']; evidence=result['evidence_ids']; depth=result['retrieval_depth']
    if type(depth) is not int or not 1<=depth<=5 or not isinstance(news,list) or not isinstance(evidence,list):
        raise ValueError('invalid retrieval result')
    if len(news)>depth or len(evidence)>depth or len(news)!=len(evidence): raise ValueError('invalid result size')
    if any(type(x) is not int or x<=0 for x in news): raise ValueError('invalid news id')
    if any(not isinstance(x,str) or not re.fullmatch(r'(?:[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}|span[0-9]{1,9})',x) for x in evidence):
        raise ValueError('invalid evidence id')
    version=result.get('index_version')
    if version != expected_index_version:
        raise ValueError('invalid index version')
    if result.get('strategy') not in {None,'dense','bm25','hybrid','hybrid_rerank'}:
        raise ValueError('invalid strategy')
    return dict(result)


async def execute(cases_path, output_path, *, expected_sha256, adapter, scheme,
                  c65_confirmed, human_review_confirmed, cost_authorized, timeout_seconds=180,
                  expected_index_version=None):
    if not all(x is True for x in (c65_confirmed,human_review_confirmed,cost_authorized)):
        raise PermissionError('C65, human review and cost authorization must be explicitly confirmed')
    if not callable(adapter) or scheme not in {'dense','bm25','hybrid','hybrid_rerank'}:
        raise ValueError('scheme and adapter required')
    if type(timeout_seconds) not in (int,float) or not math.isfinite(timeout_seconds) or not 0<timeout_seconds<=1800:
        raise ValueError('invalid timeout')
    source=read_frozen(cases_path,expected_sha256)
    cases=validate_dataset([json.loads(line) for line in source.decode('utf-8').splitlines() if line.strip()],
                           require_verified=True)
    versions={item.index_version for case in cases for item in case.evidence}
    if expected_index_version is not None and (not isinstance(expected_index_version,str) or
            not re.fullmatch(r'[a-z][a-z0-9_]{0,59}',expected_index_version)):
        raise ValueError('invalid frozen index version')
    if not versions and expected_index_version is None:
        raise ValueError('frozen index version required for a dataset without evidence')
    frozen_version=next(iter(versions)) if versions else expected_index_version
    if not isinstance(frozen_version,str) or not re.fullmatch(r'[a-z][a-z0-9_]{0,59}',frozen_version):
        raise ValueError('invalid frozen index version')
    if expected_index_version is not None and expected_index_version!=frozen_version:
        raise ValueError('frozen index version conflicts with dataset')
    if any(not re.fullmatch(r'[A-Za-z0-9_-]{1,48}',case.id)
           or re.match(r'(?i)^(?:sk[-_]|token[-_]|bearer[-_])',case.id) for case in cases):
        raise ValueError('case ids must use safe identifiers')
    if Path(cases_path).resolve()==Path(output_path).resolve(): raise ValueError('output conflicts with dataset')
    fd=os.open(output_path,os.O_WRONLY|os.O_CREAT|os.O_EXCL,0o600)
    with os.fdopen(fd,'w',encoding='utf-8') as out:
        os.fchmod(out.fileno(),0o600)
        for case in cases:
            try:
                read_frozen(cases_path,expected_sha256)
            except (OSError,ValueError):
                out.write(json.dumps({'id':case.id,'status':'dataset_changed','scheme':scheme})+'\n'); out.flush()
                raise
            started=perf_counter()
            try:
                result=await asyncio.wait_for(adapter(case),timeout=timeout_seconds)
                result=safe_result(result,frozen_version)
                row={**result,'id':case.id,'scheme':scheme,'status':result['status']}
            except TimeoutError:
                row={'id':case.id,'scheme':scheme,'status':'timeout'}
            except Exception:
                row={'id':case.id,'scheme':scheme,'status':'error','reason':'adapter_failed'}
            try:
                read_frozen(cases_path,expected_sha256)
            except (OSError,ValueError):
                out.write(json.dumps({'id':case.id,'status':'dataset_changed','scheme':scheme})+'\n'); out.flush()
                raise ValueError('frozen dataset changed during execution') from None
            row.update(dataset_sha256=expected_sha256,elapsed_seconds=perf_counter()-started)
            out.write(json.dumps(row,ensure_ascii=False,allow_nan=False)+'\n'); out.flush()
