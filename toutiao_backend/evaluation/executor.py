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
from contextvars import ContextVar
from datetime import datetime
from pathlib import Path
from time import perf_counter
from .dataset import validate_dataset

_execution_authorized=ContextVar('evaluation_execution_authorized',default=False)
_execution_index=ContextVar('evaluation_execution_index',default=None)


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
        if case.time_condition:
            # No structured conversion from annotation to S03 hard filters exists yet.
            return {'status':'error','reason':'time_constraint_unverified'}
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
    """One metered manager shared by S04 memory, generation and S03 query analysis."""
    def __init__(self, sessions, search, settings, budget, execution, *, user_id, authorization, conversation_for,
                 judge_enabled=False, judge_timeout=30, judge_settings=None, judge_budget=None, judge_kind='basic'):
        from services.answer import AnswerService
        from services.chat.execution import ChatExecution
        from services.rag.search import SearchCoordinator
        from .budget_guard import guarded_manager
        if (type(user_id) is not int or user_id<=0 or not isinstance(authorization,str) or not authorization.strip()
                or not callable(conversation_for) or not isinstance(execution,ChatExecution)
                or not isinstance(search,SearchCoordinator)):
            raise ValueError('authenticated user, coordinator and admission required')
        manager=guarded_manager(settings,budget)
        isolated_search=SearchCoordinator(search.retrieval,manager=manager)
        self.service=AnswerService(sessions,manager,isolated_search,answer_manager=manager)
        self.authorization=authorization; self.conversation_for=conversation_for
        self.execution=execution; self.user_id=user_id
        self.index_store=search.retrieval.branches.store
        if type(judge_enabled) is not bool or type(judge_timeout) is not int or not 1<=judge_timeout<=120:
            raise ValueError('invalid judge configuration')
        if judge_kind not in {'basic','ragas_faithfulness'}: raise ValueError('invalid judge kind')
        self.judge_kind=judge_kind
        if (judge_settings is None)!=(judge_budget is None):
            raise ValueError('judge settings and budget must be provided together')
        if judge_budget is not None and (not judge_enabled or judge_budget is budget):
            raise ValueError('independent judge budget requires enabled judge and separate budget')
        self.judge_manager=guarded_manager(judge_settings,judge_budget) if judge_budget is not None else manager
        self.max_total_calls=budget.max_calls+(judge_budget.max_calls if judge_budget is not None else 0)
        self.sessions=sessions; self.manager=manager; self.judge_enabled=judge_enabled; self.judge_timeout=judge_timeout

    async def _snapshot(self,conversation_id,version_id):
        from sqlalchemy import select
        from models.conversation import Conversation,ChatMessage,AnswerVersion,CitationSnapshot
        async with self.sessions() as session:
            version=(await session.execute(select(AnswerVersion).join(ChatMessage,
                AnswerVersion.message_id==ChatMessage.id).join(Conversation,
                ChatMessage.conversation_id==Conversation.id).where(Conversation.user_id==self.user_id,
                Conversation.id==conversation_id,AnswerVersion.id==version_id,
                AnswerVersion.status=='completed'))).scalar_one_or_none()
            if version is None: raise LookupError('answer snapshot unavailable')
            citations=(await session.execute(select(CitationSnapshot).where(
                CitationSnapshot.answer_version_id==version_id).order_by(CitationSnapshot.label))).scalars().all()
            return version.content,[item.text for item in citations]

    async def __call__(self, case):
        if not _execution_authorized.get():
            raise PermissionError('evaluation gate required')
        if case.time_condition:
            return {'status':'error','reason':'time_constraint_unverified'}
        async def check_index():
            version=_execution_index.get()
            if not version or self.index_store.version!=version:
                raise ValueError('index version mismatch')
            await asyncio.to_thread(self.index_store.check_active)
        try:
            await check_index()
        except Exception:
            return {'status':'error','reason':'index_version_unavailable_or_mismatch'}
        conversation=await self.conversation_for(case)
        payload={'request':{'question':case.question},'dataset_version':case.dataset_version}
        key='evaluation-'+hashlib.sha256((case.dataset_version+'\0'+case.id).encode()).hexdigest()
        judge={'status':'not_requested','supported':None,'score':None}; index_changed=False
        async def operation(request_id,lease):
            nonlocal index_changed
            output=await self.service.answer(self.authorization,conversation,payload['request'],request_id=request_id)
            if self.judge_enabled and output.get('status') in {'complete','partial'}:
                try:
                    import html
                    from .judge import MeteredJudge
                    try: await check_index()
                    except Exception:
                        index_changed=True
                        return output
                    answer,contexts=await self._snapshot(conversation,output.get('answer_version_id'))
                    if self.judge_kind=='ragas_faithfulness':
                        from .ragas_faithfulness import _faithfulness_admitted
                        value=await asyncio.wait_for(_faithfulness_admitted(manager=self.judge_manager,capability=lease,
                            question=case.question,response=html.unescape(answer),contexts=contexts,
                            model_id=self.judge_manager.budget.model_id),timeout=self.judge_timeout)
                    else:
                        decision=await asyncio.wait_for(MeteredJudge(self.judge_manager).score(question=case.question,
                            response=html.unescape(answer),contexts=contexts,c65_confirmed=True,
                            human_review_confirmed=True,cost_authorized=True,limiter=self.execution.limiter,
                            admission=lease,model_id=self.judge_manager.budget.model_id),timeout=self.judge_timeout)
                    try: await check_index()
                    except Exception:
                        index_changed=True
                        return output
                    if self.judge_kind=='ragas_faithfulness': judge.update(status='ok',score=value)
                    else: judge.update(status='ok',supported=decision.supported)
                except TimeoutError:
                    judge['status']='timeout'
                except Exception:
                    judge['status']='error'
            elif self.judge_enabled:
                judge['status']='no_answer'
            return output
        result=await self.execution.run(self.user_id,conversation,key,payload,operation,with_admission=True,
                                        with_capability=self.judge_kind=='ragas_faithfulness')
        if result.get('duplicate'): return {'status':'error','reason':'duplicate_request'}
        if index_changed: return {'status':'error','reason':'index_version_unavailable_or_mismatch'}
        output=result['result']; state=result['state']
        try:
            await check_index()
        except Exception:
            return {'status':'error','reason':'index_version_unavailable_or_mismatch'}
        if output.get('status')=='service_error': return {'status':'error','reason':'answer_service_error'}
        row={'status':'ok','kind':'answer','answer_status':output.get('status'),
             'answer_version_id':state.get('answer_version_id'),'judge_status':judge['status'],
             'judge_supported':judge['supported'],'judge_score':judge['score']}
        return row


def safe_result(result, expected_index_version, scheme):
    """Accept only bounded retrieval identifiers and fixed operational enums."""
    if not isinstance(result,dict): raise ValueError('invalid adapter result')
    status=result.get('status')
    if status=='error':
        if set(result)!={'status','reason'} or result['reason'] not in {
            'search_unavailable','index_version_unavailable_or_mismatch','adapter_failed','duplicate_request','answer_service_error','time_constraint_unverified','strategy_mismatch'}:
            raise ValueError('invalid error result')
        return dict(result)
    if result.get('kind')=='answer':
        if (set(result)!={'status','kind','answer_status','answer_version_id','judge_status','judge_supported','judge_score'} or status!='ok' or
                result['answer_status'] not in {'complete','partial','insufficient','out_of_coverage',
                    'clarification_required','service_error','stale_evidence','scope_changed','insufficient_budget','non_news'} or
                (result['answer_version_id'] is not None and (not isinstance(result['answer_version_id'],str) or
                  not re.fullmatch(r'[0-9a-f]{32}',result['answer_version_id']))) or
                result['judge_status'] not in {'not_requested','ok','timeout','error','no_answer','blocked_admission'} or
                (result['judge_status']=='ok' and not ((type(result['judge_supported']) is bool and result['judge_score'] is None)
                   or (result['judge_supported'] is None and type(result['judge_score']) in (float,int) and
                       math.isfinite(result['judge_score']) and 0<=result['judge_score']<=1))) or
                (result['judge_status']!='ok' and (result['judge_supported'] is not None or result['judge_score'] is not None))):
            raise ValueError('invalid answer result')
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
    if result.get('strategy')!=scheme:
        return {'status':'error','reason':'strategy_mismatch'}
    return dict(result)


async def execute(cases_path, output_path, *, expected_sha256, adapter, scheme,
                  c65_confirmed, human_review_confirmed, cost_authorized, timeout_seconds=180,
                  expected_index_version=None):
    if not all(x is True for x in (c65_confirmed,human_review_confirmed,cost_authorized)):
        raise PermissionError('C65, human review and cost authorization must be explicitly confirmed')
    if not callable(adapter) or scheme not in {'dense','bm25','hybrid','hybrid_rerank','answer'}:
        raise ValueError('scheme and adapter required')
    if (scheme=='answer') != isinstance(adapter,AnswerAdapter):
        raise ValueError('answer scheme requires controlled adapter')
    if scheme!='answer' and (not isinstance(adapter,SearchAdapter) or adapter.mode!=scheme):
        raise ValueError('retrieval scheme must match SearchAdapter mode')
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
                token=_execution_authorized.set(True)
                index_token=_execution_index.set(frozen_version)
                try:
                    result=({'status':'error','reason':'time_constraint_unverified'} if case.time_condition
                            else await asyncio.wait_for(adapter(case),timeout=timeout_seconds))
                finally:
                    _execution_index.reset(index_token)
                    _execution_authorized.reset(token)
                result=safe_result(result,frozen_version,scheme)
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
