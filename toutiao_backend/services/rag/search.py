"""S03 evidence-only orchestration, temporal coverage and bounded retry."""
import asyncio
import re
from datetime import datetime, timezone
from time import perf_counter
from qdrant_client import models
from .query_analysis import analyze_query
from .retrieval import SearchBranches, RetrievalService
from .temporal import interpret_time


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
                     news_id=None, category_id=None, rewrite=False, model_id=None):
        started = perf_counter()
        SearchBranches.validate(query, 30)
        if mode not in RetrievalService.MODES or type(top_k) is not int or not 1 <= top_k <= 5:
            raise ValueError('Invalid mode or top_k')
        for value in (news_id, category_id):
            if value is not None and (type(value) is not int or value <= 0):
                raise ValueError('Scope identifiers must be positive integers')
        if type(rewrite) is not bool:
            raise ValueError('rewrite must be boolean')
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
        if time.kind == 'publication' and low and high and (time.end <= low or time.start > high):
            return {'status': 'out_of_coverage', 'coverage': coverage,
                    'coverage_status': 'outside_bounds',
                    'historical_search_available': True, 'evidence': []}
        if (time.kind == 'publication' and low and high
                and (time.start < low or time.end > high)):
            coverage_status = 'partially_outside_bounds'
        clauses = []
        for field, value in [('news_id', news_id), ('category_id', category_id)]:
            if value is not None:
                clauses.append(models.FieldCondition(key=field, match=models.MatchValue(value=value)))
        if time.kind == 'publication':
            clauses.append(models.FieldCondition(key='publish_time',
                range=models.DatetimeRange(gte=time.start, lt=time.end)))
        criteria = models.Filter(must=clauses) if clauses else None
        analysis = await analyze_query(original, manager=self.manager, rewrite=rewrite, model_id=model_id)
        try:
            result = await self.retrieval.search(analysis.query, mode=mode, criteria=criteria, top_k=top_k)
            attempts = [{'query_source': 'rewritten' if analysis.query != original else 'original',
                         'status': result['status'], 'strategy': result.get('strategy'),
                         'counts': result.get('counts'), 'timings': result.get('timings'),
                         'warnings': result.get('warnings', [])}]
            searches = 1
            # A single original-query fallback supplies a concrete alternative direction.
            if not result['evidence'] and analysis.query != original:
                result = await self.retrieval.search(original, mode=mode, criteria=criteria, top_k=top_k)
                attempts.append({'query_source': 'original', 'status': result['status'],
                                 'strategy': result.get('strategy'), 'counts': result.get('counts'),
                                 'timings': result.get('timings'), 'warnings': result.get('warnings', [])})
                searches = 2
            result.update(coverage=coverage, coverage_status=coverage_status,
                          intent='current_news' if news_id else 'news',
                          time_kind=time.kind, time_source=time.source,
                          rewrite_status=analysis.rewrite_status, retrieval_count=searches)
            result['attempts'] = attempts
            result['coverage_seconds'] = coverage_seconds
            result['total_seconds'] = perf_counter() - started
            return result
        except Exception:
            return {'status': 'service_error', 'reason': 'retrieval_unavailable',
                    'coverage': coverage, 'evidence': []}
