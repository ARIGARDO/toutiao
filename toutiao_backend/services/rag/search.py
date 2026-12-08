"""S03 evidence-only orchestration, temporal coverage and bounded retry."""
import asyncio
import re
from datetime import datetime, timezone
from time import perf_counter
from qdrant_client import models
from .query_analysis import analyze_query
from .retrieval import SearchBranches, RetrievalService
from .temporal import interpret_time, TimeConstraint


class SearchCoordinator:
    def __init__(self, retrieval, *, manager=None):
        self.retrieval = retrieval
        self.manager = manager

    async def coverage(self):
        """Coverage of currently valid indexed publication instants, not coverage completeness."""
        store = self.retrieval.branches.store
        dates = []
        offset = None
        while True:
            points, offset = await asyncio.to_thread(
                store.client.scroll, store.collection, offset=offset, limit=128,
                with_payload=True, with_vectors=False)
            valid = await self.retrieval.validator.valid_points(points)
            for point in valid:
                value = point.payload.get('publish_time')
                if value:
                    date = datetime.fromisoformat(value.replace('Z', '+00:00'))
                    if date.utcoffset() is None:
                        raise ValueError('Index publication time lacks timezone')
                    dates.append(date.astimezone(timezone.utc))
            if offset is None:
                break
        await asyncio.to_thread(store.check_active)
        return (min(dates), max(dates)) if dates else (None, None)

    async def search(self, query, *, now, mode='hybrid_rerank', top_k=5,
                     news_id=None, category_id=None, rewrite=False, model_id=None, include_criteria=False,
                     context_terms=None, publication_scope=None):
        started = perf_counter()
        SearchBranches.validate(query, 30)
        if mode not in RetrievalService.MODES or type(top_k) is not int or not 1 <= top_k <= 5:
            raise ValueError('Invalid mode or top_k')
        for value in (news_id, category_id):
            if value is not None and (type(value) is not int or value <= 0):
                raise ValueError('Scope identifiers must be positive integers')
        if type(rewrite) is not bool:
            raise ValueError('rewrite must be boolean')
        if type(include_criteria) is not bool:
            raise ValueError('include_criteria must be boolean')
        if context_terms is not None and (not isinstance(context_terms,str) or not context_terms.strip()
                                          or len(context_terms)>80):
            raise ValueError('invalid contextual reference')
        if publication_scope is not None and (not isinstance(publication_scope, TimeConstraint)
                or publication_scope.kind != 'publication' or publication_scope.start is None
                or publication_scope.end is None or publication_scope.start.utcoffset() is None
                or publication_scope.end.utcoffset() is None or publication_scope.start >= publication_scope.end):
            raise ValueError('invalid publication scope')
        original = query.strip()
        unscoped = news_id is None and category_id is None
        if unscoped and original in {'你好', '您好', '嗨', 'hello', 'Hello'}:
            return {'status': 'non_news', 'intent': 'smalltalk', 'evidence': []}
        if unscoped and (re.fullmatch(r'\s*\d+\s*[+\-×*]\s*\d+\s*[=？?]?\s*', original)
                or original in {'你是谁', '你能做什么'}
                or (re.match(r'^(什么是|解释一下什么是)', original)
                    and not re.search(r'新闻|报道|最近|事件|本文|当前|这篇', original))):
            return {'status': 'non_news', 'intent': 'general', 'evidence': []}
        if ('本文' in original or '这篇新闻' in original or '当前新闻' in original) and news_id is None:
            return {'status': 'clarification_required', 'reason': 'current_news_required', 'evidence': []}
        # Hard constraints are derived only from the original input and explicit scope.
        time = await interpret_time(original, now=now, manager=self.manager, model_id=model_id)
        if time.kind == 'clarify':
            return {'status': 'clarification_required', 'reason': 'time_ambiguous', 'evidence': []}
        try:
            coverage_started = perf_counter()
            low, high = await self.coverage()
            coverage_seconds = perf_counter() - coverage_started
        except Exception:
            return {'status': 'service_error', 'reason': 'coverage_unavailable', 'evidence': []}
        coverage = {'start': low.isoformat() if low else None,
                    'end': high.isoformat() if high else None}
        coverage_status = 'unknown' if low is None or high is None else 'within_bounds'
        if publication_scope is not None and low and high and (publication_scope.end <= low or publication_scope.start > high):
            return {'status':'out_of_coverage', 'coverage':coverage, 'coverage_status':'outside_bounds',
                    'historical_search_available':True, 'time_source':publication_scope.source, 'evidence':[]}
        if time.kind == 'publication' and low and high and (time.end <= low or time.start > high):
            return {'status': 'out_of_coverage', 'coverage': coverage,
                    'coverage_status': 'outside_bounds',
                    'historical_search_available': True, 'time_source': time.source, 'evidence': []}
        if (time.kind == 'publication' and low and high
                and (time.start < low or time.end > high)):
            coverage_status = 'partially_outside_bounds'
        clauses = []
        for field, value in [('news_id', news_id), ('category_id', category_id)]:
            if value is not None:
                clauses.append(models.FieldCondition(key=field, match=models.MatchValue(value=value)))
        if publication_scope is not None:
            clauses.append(models.FieldCondition(key='publish_time',
                range=models.DatetimeRange(gte=publication_scope.start, lt=publication_scope.end)))
        if time.kind == 'publication':
            clauses.append(models.FieldCondition(key='publish_time',
                range=models.DatetimeRange(gte=time.start, lt=time.end)))
        criteria = models.Filter(must=clauses) if clauses else None
        analysis = await analyze_query(original, manager=self.manager, rewrite=rewrite, model_id=model_id)
        query_text=analysis.query + (' ' + context_terms if context_terms else '')
        fallback_query=original + (' ' + context_terms if context_terms else '')
        try:
            result = await self.retrieval.search(query_text, mode=mode, criteria=criteria, top_k=top_k)
            attempts = [{'query_source': 'rewritten' if analysis.query != original else 'original',
                         'status': result['status'], 'strategy': result.get('strategy'),
                         'counts': result.get('counts'), 'timings': result.get('timings'),
                         'warnings': result.get('warnings', [])}]
            searches = 1
            # A single original-query fallback supplies a concrete alternative direction.
            if not result['evidence'] and analysis.query != original:
                result = await self.retrieval.search(fallback_query, mode=mode, criteria=criteria, top_k=top_k)
                attempts.append({'query_source': 'original', 'status': result['status'],
                                 'strategy': result.get('strategy'), 'counts': result.get('counts'),
                                 'timings': result.get('timings'), 'warnings': result.get('warnings', [])})
                searches = 2
            result.update(coverage=coverage, coverage_status=coverage_status,
                          intent='current_news' if news_id else 'news',
                          time_kind=time.kind, time_source=time.source,
                          rewrite_status=analysis.rewrite_status, retrieval_count=searches)
            result['attempts'] = attempts
            if include_criteria:
                result['_criteria'] = criteria
            result['coverage_seconds'] = coverage_seconds
            result['total_seconds'] = perf_counter() - started
            return result
        except Exception:
            return {'status': 'service_error', 'reason': 'retrieval_unavailable',
                    'coverage': coverage, 'evidence': []}


async def _verify_reranker(path, manifest_path):
    """Verify the S01 locked reranker artifacts before opening a search service."""
    import hashlib
    import json
    from pathlib import Path
    root = Path(path).resolve()
    manifest = json.loads(Path(manifest_path).read_text(encoding='utf-8'))
    entry = next((item for item in manifest if item.get('model') == 'BAAI/bge-reranker-base'), None)
    if not entry or not isinstance(entry.get('sha256'), dict) or not entry['sha256']:
        raise ValueError('Verified reranker manifest required')
    def verify():
        for name, expected in entry['sha256'].items():
            artifact = (root / name).resolve()
            if not artifact.is_relative_to(root):
                raise ValueError('Invalid reranker manifest path')
            with artifact.open('rb') as stream:
                digest = hashlib.file_digest(stream, 'sha256').hexdigest()
            if digest != expected:
                raise ValueError('Reranker artifact differs from locked manifest')
    await asyncio.to_thread(verify)


def open_search(config, sessions, reranker_path=None, *, manager=None):
    """Own both local model adapters and Qdrant client; caller owns database sessions."""
    from contextlib import asynccontextmanager
    from config.index_conf import resolve_reranker_path
    import json
    from .local_models import LocalModel
    from .vector_store import VectorStore
    from services.indexing.source import NewsSource
    from services.indexing.queue import TaskQueue
    from services.indexing.engine import Indexer, settle

    @asynccontextmanager
    async def lifetime():
        resolved_reranker = resolve_reranker_path(config, reranker_path)
        identity = await asyncio.to_thread(config.identity)
        await _verify_reranker(resolved_reranker, config.model_manifest)
        store = VectorStore(config.qdrant_url, config.version, identity=identity, alias=config.alias)
        embedding = reranker = None
        try:
            await asyncio.to_thread(store.check_active)
            embedding = LocalModel(config.embedding_path, device=config.device)
            reranker = LocalModel(resolved_reranker, kind='reranker', device=config.device)
            legacy = json.loads(config.legacy_manifest.read_text()) if config.legacy_manifest else None
            source = NewsSource(sessions, legacy_manifest=legacy)
            queue = TaskQueue(sessions, store.collection, config.alias)
            validator = Indexer(source, queue, None, None, store)
            yield SearchCoordinator(RetrievalService(SearchBranches(store, embedding), validator, reranker),
                                    manager=manager)
        finally:
            try:
                if embedding is not None:
                    await settle(asyncio.to_thread(embedding.close))
            finally:
                try:
                    if reranker is not None:
                        await settle(asyncio.to_thread(reranker.close))
                finally:
                    await settle(asyncio.to_thread(store.close))
    return lifetime()
