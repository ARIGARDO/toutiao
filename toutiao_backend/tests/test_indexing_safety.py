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
