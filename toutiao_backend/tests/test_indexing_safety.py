import asyncio
import threading
import unittest
from config.index_conf import IndexSettings
from services.indexing.engine import settle


class SafetyTests(unittest.IsolatedAsyncioTestCase):
    async def test_cancel_waits_for_side_effect_completion(self):
        started, release = threading.Event(), threading.Event()
        result = []
        def effect():
            started.set()
            release.wait(timeout=2)
            result.append("completed")
        task = asyncio.create_task(settle(asyncio.to_thread(effect)))
        await asyncio.to_thread(started.wait)
        task.cancel()
        await asyncio.sleep(0.01)
        self.assertFalse(task.done())
        release.set()
        with self.assertRaises(asyncio.CancelledError):
            await task
        self.assertEqual(result, ["completed"])

    async def test_configuration_name_boundaries(self):
        config = dict(version="v" * 60, alias="a" * 60,
                      embedding_path="/tmp/models", model_manifest="/tmp/manifest")
        self.assertEqual(len(IndexSettings(**config).alias), 60)
        for key in ("version", "alias"):
            with self.assertRaises(ValueError):
                IndexSettings(**{**config, key: "a" * 61})


class ImportValidationTests(unittest.TestCase):
    def test_mysql_ranges(self):
        import json
        from services.indexing.importer import ImportNews
        base = dict(id=1, title="标题", content="内容", category_id=1,
                    publish_time="2024-01-01T08:00:00+08:00")
        for key, value in [("id", 0), ("id", 4294967296), ("id", True),
                           ("category_id", -1), ("content", "中" * 21846),
                           ("publish_time", None)]:
            with self.subTest(key=key), self.assertRaises(ValueError):
                ImportNews.model_validate_json(json.dumps({**base, key: value}))
        self.assertEqual(ImportNews.model_validate_json(json.dumps({**base, "id":4294967295})).id,4294967295)
