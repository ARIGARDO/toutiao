"""Boundary and isolated Qdrant checks for S03 retrieval branches."""
import os
import unittest
from datetime import datetime, timezone
from types import SimpleNamespace
from uuid import uuid4
from qdrant_client import models
from services.rag.retrieval import SearchBranches, RetrievalService
from services.rag.news_loader import project_news
from services.rag.vector_store import VectorStore


class InputTests(unittest.TestCase):
    def test_limits_and_query(self):
        for query, limit in [(None, 1), (' ', 1), ('x' * 4097, 1), ('x', 0), ('x', -1),
                             ('x', 31), ('x', True)]:
            with self.subTest(query=str(query)[:10], limit=limit):
                with self.assertRaises(ValueError):
                    SearchBranches.validate(query, limit)
        for limit in (1, 30):
            SearchBranches.validate('中文 A123', limit)


@unittest.skipUnless(os.getenv('S03_QDRANT_TESTS') == '1', 'isolated Qdrant test required')
class BranchTests(unittest.IsolatedAsyncioTestCase):
    async def test_native_branches_and_same_filter(self):
        alias = 's03test_' + uuid4().hex[:12]
        store = VectorStore('http://127.0.0.1:16333', 'v1', identity='s03-test', alias=alias)
        class Embedding:
            async def infer(self, texts):
                import numpy as np
                return np.array([[1.] + [0.] * 1023])
        try:
            store.create()
            for news_id, text, category in [(1, '星海科技 A123 发布于2024年', 1),
                                             (2, '其他科技 A123 2024', 2)]:
                doc = project_news(SimpleNamespace(id=news_id, title='测试', content=text,
                    category_id=category, publish_time=None, author=None))
                chunk = SimpleNamespace(index=0, start=0, end=len(doc.clean.text),
                    text=doc.clean.text, encoded_text=doc.title + ' ' + doc.clean.text,
                    source_spans=doc.clean.spans, revision='chunk')
                store.write(doc, [chunk], [[1.] + [0.] * 1023])
            store.activate()
            branch = SearchBranches(store, Embedding())
            criteria = models.Filter(must=[models.FieldCondition(key='category_id',
                                      match=models.MatchValue(value=1))])
            dense = await branch.dense('星海科技', criteria=criteria)
            self.assertEqual([p.payload['news_id'] for p in dense], [1])
            for query in ('星海科技', '2024', 'A123', '星海科技 A123 2024'):
                hits = await branch.lexical(query, criteria=criteria)
                self.assertEqual([p.payload['news_id'] for p in hits], [1], query)
            # Unknown publication times are excluded from a hard date range.
            dated = models.Filter(must=[models.FieldCondition(key='publish_time',
                range=models.DatetimeRange(gte=datetime(2023,1,1,tzinfo=timezone.utc),
                                           lt=datetime(2024,1,1,tzinfo=timezone.utc)))])
            self.assertEqual(await branch.lexical('A123', criteria=dated), [])
            self.assertEqual(len(await branch.lexical('A123')), 2)
            class Validator:
                calls = 0
                async def valid_points(self, points):
                    self.calls += 1
                    return [p for p in points if p.payload['news_id'] == 1]
            class Reranker:
                async def infer(self, pairs):
                    return [0.75] * len(pairs)
            validator = Validator()
            service = RetrievalService(branch, validator, Reranker())
            for mode in ('dense', 'bm25', 'hybrid', 'hybrid_rerank'):
                result = await service.search('星海科技 A123 2024', mode=mode, criteria=criteria)
                self.assertEqual(result['status'], 'ok')
                self.assertEqual([p['payload']['news_id'] for p in result['evidence']], [1])
                self.assertEqual(result['strategy'], mode)
                self.assertGreaterEqual(result['timings']['validation_final_seconds'], 0)
                if mode == 'hybrid_rerank':
                    self.assertEqual(result['evidence'][0]['rerank_score'], 0.75)
                    self.assertEqual(result['evidence'][0]['rank'], 1)
            self.assertEqual(validator.calls, 8)
            with self.assertRaises(ValueError):
                await service.search('test', top_k=0)
            with self.assertRaises(ValueError):
                await service.search('test', mode='invalid')
            class BadReranker:
                async def infer(self, pairs):
                    return [float('nan')] * len(pairs)
            service.reranker = BadReranker()
            result = await service.search('星海科技', criteria=criteria)
            self.assertIn('reranker_unavailable', result['warnings'])
            self.assertEqual(result['strategy'], 'hybrid')
        finally:
            store.client.update_collection_aliases([models.DeleteAliasOperation(
                delete_alias=models.DeleteAlias(alias_name=alias))])
            store.client.delete_collection(store.collection)
            store.close()

    async def test_qdrant_native_rrf_fixed_rankings(self):
        alias = 's03rrf_' + uuid4().hex[:12]
        store = VectorStore('http://127.0.0.1:16333', 'v1', identity='s03-rrf', alias=alias)
        try:
            store.create()
            vectors = [[1., 0.] + [0.] * 1022, [0., 1.] + [0.] * 1022,
                       [0.70710678, 0.70710678] + [0.] * 1022]
            store.client.upsert(store.collection, points=[models.PointStruct(id=i, vector=v,
                                  payload={'name': str(i)}) for i, v in enumerate(vectors, 1)], wait=True)
            fused = store.client.query_points(store.collection, prefetch=[
                models.Prefetch(query=[1., 0.] + [0.] * 1022, limit=3),
                models.Prefetch(query=[0., 1.] + [0.] * 1022, limit=3)],
                query=models.FusionQuery(fusion=models.Fusion.RRF), limit=3).points
            self.assertEqual(fused[-1].id, 3)
            self.assertEqual({p.id for p in fused[:2]}, {1, 2})
            self.assertAlmostEqual(fused[-1].score, 2 / 3, places=5)
            for point in fused[:2]:
                self.assertAlmostEqual(point.score, 1 / 2 + 1 / 4, places=5)
        finally:
            store.client.delete_collection(store.collection)
            store.close()


class FaultTests(unittest.IsolatedAsyncioTestCase):
    async def test_branch_failures_preserve_scope_and_surface_full_outage(self):
        import numpy as np
        from unittest.mock import AsyncMock
        point = SimpleNamespace(id=1, score=.5, payload={'encoded_text':'自编正文'})
        store = SimpleNamespace(version='v1', identity='test')
        criteria = models.Filter(must=[models.FieldCondition(key='news_id', match=models.MatchValue(value=7))])
        class Validator:
            async def valid_points(self, points):
                return points
        branch = SimpleNamespace(validate=SearchBranches.validate, store=store,
            dense=AsyncMock(side_effect=RuntimeError('embedding')),
            lexical=AsyncMock(return_value=[point]))
        service=RetrievalService(branch,Validator(),None)
        result=await service.search('自编查询',mode='hybrid',criteria=criteria)
        self.assertEqual(result['strategy'],'bm25')
        self.assertEqual(result['warnings'],['dense_unavailable'])
        self.assertIs(branch.lexical.await_args.kwargs['criteria'],criteria)
        branch.dense=AsyncMock(return_value=([point],np.array([1.]).tolist()))
        branch.lexical=AsyncMock(side_effect=RuntimeError('bm25'))
        result=await service.search('自编查询',mode='hybrid',criteria=criteria)
        self.assertEqual(result['strategy'],'dense')
        self.assertEqual(result['warnings'],['bm25_unavailable'])
        self.assertIs(branch.dense.await_args.kwargs['criteria'],criteria)
        branch.dense=AsyncMock(side_effect=RuntimeError('qdrant down'))
        with self.assertRaisesRegex(RuntimeError,'All retrieval branches unavailable'):
            await service.search('自编查询',mode='hybrid',criteria=criteria)
