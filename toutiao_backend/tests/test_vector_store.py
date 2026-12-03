"""Opt-in integration against a disposable namespace in the local Qdrant server."""
from types import SimpleNamespace
import unittest
import os
from uuid import uuid4
from datetime import datetime
from qdrant_client import models
from services.rag.news_loader import project_news
from services.rag.vector_store import VectorStore


@unittest.skipUnless(os.getenv("S02_QDRANT_TESTS") == "1", "explicit isolated Qdrant test required")
class VectorTests(unittest.TestCase):
    def setUp(self):
        self.alias = "s02test_" + uuid4().hex[:12]
        self.store = VectorStore("http://127.0.0.1:16333", "v1", identity="synthetic-test", alias=self.alias)
        self.collections = []

    def tearDown(self):
        self.store.client.update_collection_aliases([
            models.DeleteAliasOperation(delete_alias=models.DeleteAlias(alias_name=self.alias))
        ])
        for name in self.collections:
            self.store.client.delete_collection(name)
        self.store.close()

    def test_native_index_idempotency_versions_and_invalid_vectors(self):
        store = self.store
        store.create()
        self.collections.append(store.collection)
        store.verify()
        row = SimpleNamespace(id=1, title="人工智能", content="人工智能芯片 A123",
                              category_id=1, publish_time=None, author=None)
        doc = project_news(row)
        chunk = SimpleNamespace(index=0, start=0, end=len(doc.clean.text),
                                text=doc.clean.text, encoded_text=doc.title + " " + doc.clean.text,
                                source_spans=doc.clean.spans, revision="chunk1")
        for _ in range(3):
            self.assertEqual(store.write(doc, [chunk], [[1.] + [0.] * 1023]), 1)
        duplicate = project_news(SimpleNamespace(
            id=2, title=row.title, content=row.content, category_id=1,
            publish_time=datetime(2024, 1, 2), author="another source"))
        store.write(duplicate, [chunk], [[1.] + [0.] * 1023])
        self.assertEqual(store.count_news(2), 1)
        self.assertEqual(store.count_news(1), 1)
        hits = store.client.query_points(store.collection, query=models.TextQuery(text="人工智能"),
                                        using="text", with_payload=True).points
        self.assertEqual(len(hits), 2)
        payloads = {hit.payload["news_id"]: hit.payload for hit in hits}
        self.assertIsNone(payloads[1]["author"])
        self.assertIsNone(payloads[1]["publish_time"])
        self.assertEqual(payloads[2]["author"], "another source")
        self.assertEqual(payloads[2]["publish_time"], duplicate.publish_time.isoformat())
        store.delete_news(2)
        row.content = "2024年 A123"
        numeric_doc = project_news(row)
        numeric_chunk = SimpleNamespace(index=0, start=0, end=len(numeric_doc.clean.text),
            text=numeric_doc.clean.text, encoded_text=numeric_doc.title + " " + numeric_doc.clean.text,
            source_spans=numeric_doc.clean.spans, revision="chunk2")
        store.write(numeric_doc, [numeric_chunk], [[1.] + [0.] * 1023])
        numeric = store.client.query_points(store.collection, query=models.TextQuery(text="2024"),
                                           using="identifiers", with_payload=True).points
        self.assertEqual(numeric[0].payload["body"], "2024年 A123")
        store.delete_news(1, except_revision=doc.revision)
        store.activate()
        store.check_active()
        other = VectorStore("http://127.0.0.1:16333", "v2", identity="new-model", alias=self.alias)
        try:
            other.create()
            self.collections.append(other.collection)
            with self.assertRaises(ValueError):
                other.check_active()
            with self.assertRaises(ValueError):
                wrong = VectorStore("http://127.0.0.1:16333", "v1", identity="wrong", alias=self.alias)
                try:
                    wrong.verify()
                finally:
                    wrong.close()
            for vector in [[1.], [float("nan")] * 1024, [float("inf")] * 1024]:
                with self.assertRaises(ValueError):
                    store.write(doc, [chunk], [vector])
            self.assertEqual(store.count_news(1), 1)
            row.content += "新版本"
            newer = project_news(row)
            store.write(newer, [chunk], [[1.] + [0.] * 1023])
            self.assertEqual(store.count_news(1), 2)
            store.delete_news(1, except_revision=newer.revision)
            self.assertEqual(store.count_news(1), 1)
            store.delete_news(1)
            self.assertEqual(store.count_news(1), 0)
        finally:
            other.close()
