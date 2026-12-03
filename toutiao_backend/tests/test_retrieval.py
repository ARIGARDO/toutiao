"""Boundary and isolated Qdrant checks for S03 retrieval branches."""
import os
import unittest
from types import SimpleNamespace
from uuid import uuid4
from qdrant_client import models
from services.rag.retrieval import SearchBranches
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
        finally:
            store.client.update_collection_aliases([models.DeleteAliasOperation(
                delete_alias=models.DeleteAlias(alias_name=alias))])
            store.client.delete_collection(store.collection)
            store.close()
