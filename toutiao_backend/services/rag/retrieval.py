"""Qdrant retrieval primitives sharing S02's physical index and model adapter."""
import asyncio
import re
from qdrant_client import models


class SearchBranches:
    """Two logical branches; identifier and Chinese fields form one lexical branch."""

    def __init__(self, store, embedding):
        self.store = store
        self.embedding = embedding

    @staticmethod
    def validate(query, limit):
        if not isinstance(query, str) or not query.strip() or len(query) > 4096:
            raise ValueError("Query must contain 1–4096 nonblank characters")
        if type(limit) is not int or not 1 <= limit <= 30:
            raise ValueError("Candidate limit must be an integer in 1–30")

    @staticmethod
    def lexical_prefetch(query, criteria, limit):
        text = models.Prefetch(query=models.TextQuery(text=query), using="text",
                               filter=criteria, limit=limit)
        identifiers = re.findall(r"[A-Za-z0-9]+(?:[._-][A-Za-z0-9]+)*", query)
        if not identifiers:
            return text
        identifier_query = models.Prefetch(query=models.TextQuery(text=" ".join(identifiers)),
                                           using="identifiers", filter=criteria, limit=limit)
        return models.Prefetch(prefetch=[text, identifier_query],
                               query=models.FusionQuery(fusion=models.Fusion.RRF),
                               filter=criteria, limit=limit)

    async def dense(self, query, *, criteria=None, limit=30, with_vector=False):
        self.validate(query, limit)
        await asyncio.to_thread(self.store.check_active)
        vector = (await self.embedding.infer([query]))[0].tolist()
        result = await asyncio.to_thread(self.store.client.query_points, self.store.collection,
                                         query=vector, query_filter=criteria, limit=limit,
                                         with_payload=True)
        await asyncio.to_thread(self.store.check_active)
        return (result.points, vector) if with_vector else result.points

    async def lexical(self, query, *, criteria=None, limit=30):
        self.validate(query, limit)
        await asyncio.to_thread(self.store.check_active)
        branch = self.lexical_prefetch(query, criteria, limit)
        if branch.prefetch:
            result = await asyncio.to_thread(self.store.client.query_points, self.store.collection,
                                             prefetch=branch.prefetch, query=branch.query,
                                             query_filter=criteria, limit=limit, with_payload=True)
        else:
            result = await asyncio.to_thread(self.store.client.query_points, self.store.collection,
                                             query=branch.query, using=branch.using,
                                             query_filter=criteria, limit=limit, with_payload=True)
        await asyncio.to_thread(self.store.check_active)
        return result.points


class RetrievalService:
    """Fuse two logical branches and return validated, ranked evidence only."""

    MODES = {'dense', 'bm25', 'hybrid', 'hybrid_rerank'}

    def __init__(self, branches, validator, reranker):
        self.branches, self.validator, self.reranker = branches, validator, reranker
        # Both models share one online inference budget; cancellation drains work.
        self._inference_lock = asyncio.Lock()

    async def _inference(self, operation):
        from services.indexing.engine import settle
        async with self._inference_lock:
            return await settle(operation)

    async def search(self, query, *, mode='hybrid_rerank', criteria=None, top_k=5):
        import math
        from time import perf_counter
        self.branches.validate(query, 30)
        if mode not in self.MODES:
            raise ValueError('Invalid retrieval mode')
        if type(top_k) is not int or not 1 <= top_k <= 5:
            raise ValueError('top_k must be an integer in 1–5')
        started = perf_counter()
        timings = {}
        dense = lexical = None
        vector = None
        rerank_scores = {}
        warnings = []
        counts = {}
        if mode != 'bm25':
            stage_started = perf_counter()
            try:
                dense, vector = await self._inference(self.branches.dense(
                    query, criteria=criteria, with_vector=True))
                counts['dense'] = len(dense)
            except Exception:
                if mode == 'dense':
                    raise
                warnings.append('dense_unavailable')
            finally:
                timings['dense_seconds'] = perf_counter() - stage_started
        if mode != 'dense':
            stage_started = perf_counter()
            try:
                lexical = await self.branches.lexical(query, criteria=criteria)
                counts['bm25'] = len(lexical)
            except Exception:
                if mode == 'bm25':
                    raise
                warnings.append('bm25_unavailable')
            finally:
                timings['bm25_seconds'] = perf_counter() - stage_started
        if dense is None and lexical is None:
            raise RuntimeError('All retrieval branches unavailable')
        strategy = mode
        if dense is None:
            points = lexical
            strategy = 'bm25'
        elif lexical is None:
            points = dense
            strategy = 'dense'
        elif mode in {'hybrid', 'hybrid_rerank'}:
            # Qdrant is the authority for both inner lexical and outer two-way RRF.
            stage_started = perf_counter()
            dense_branch = models.Prefetch(query=vector, filter=criteria, limit=30)
            lexical_branch = self.branches.lexical_prefetch(query, criteria, 30)
            response = await asyncio.to_thread(
                self.branches.store.client.query_points, self.branches.store.collection,
                prefetch=[dense_branch, lexical_branch],
                query=models.FusionQuery(fusion=models.Fusion.RRF), query_filter=criteria,
                limit=20, with_payload=True)
            points = response.points
            timings['fusion_seconds'] = perf_counter() - stage_started
        else:
            points = dense if mode == 'dense' else lexical
        # Duplicate IDs cannot inflate evidence or consume the reranker budget.
        points = list({point.id: point for point in points}.values())[:20]
        counts['fused'] = len(points)
        stage_started = perf_counter()
        points = await self.validator.valid_points(points)
        timings['validation_before_seconds'] = perf_counter() - stage_started
        counts['valid_before_rerank'] = len(points)
        if mode == 'hybrid_rerank' and points:
            stage_started = perf_counter()
            try:
                scores = await self._inference(self.reranker.infer([
                    (query, point.payload['encoded_text']) for point in points]))
                if len(scores) != len(points) or not all(math.isfinite(float(x)) for x in scores):
                    raise ValueError('Invalid reranker scores')
                rerank_scores = {point.id: float(score) for score, point in zip(scores, points)}
                points = [point for _, point in sorted(zip(scores, points),
                          key=lambda pair: float(pair[0]), reverse=True)]
            except Exception:
                warnings.append('reranker_unavailable')
                strategy = 'hybrid' if dense is not None and lexical is not None else strategy
            finally:
                timings['rerank_seconds'] = perf_counter() - stage_started
        stage_started = perf_counter()
        points = await self.validator.valid_points(points[:top_k])
        timings['validation_final_seconds'] = perf_counter() - stage_started
        counts['returned'] = len(points)
        return {'status': 'ok' if points else 'no_evidence', 'strategy': strategy,
                'warnings': warnings, 'counts': counts,
                'timings': timings,
                'elapsed_seconds': perf_counter() - started,
                'index_version': self.branches.store.version,
                'pipeline_identity': self.branches.store.identity,
                'evidence': [{'id': str(point.id), 'payload': point.payload,
                              'retrieval_score': float(point.score),
                              'rank': rank,
                              'rerank_score': rerank_scores.get(point.id)}
                             for rank, point in enumerate(points, start=1)]}
