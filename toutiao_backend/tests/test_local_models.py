import asyncio
from pathlib import Path
import unittest
from unittest.mock import Mock, patch
import torch
import numpy as np
from services.rag.local_models import LocalModel

ROOT = Path(__file__).resolve().parents[2] / ".runtime/s01-models"


class LocalTests(unittest.IsolatedAsyncioTestCase):
    async def test_real_cpu_embedding_validation_and_close(self):
        model = LocalModel(ROOT / "bge-large-zh-v1.5", device="cpu")
        try:
            result = await model.infer(["人工测试：甲公司2024年推出A-123"])
            self.assertEqual(result.shape, (1, 1024))
            self.assertTrue(np.isfinite(result).all())
            self.assertAlmostEqual(float(np.linalg.norm(result[0])), 1, places=4)
            for value in [[], [None], [""], ["中" * 600]]:
                with self.assertRaises(ValueError):
                    await model.infer(value)
        finally:
            model.close()
        with self.assertRaises(RuntimeError):
            await model.infer(["已关闭"])

    async def test_reranker_pair_budget(self):
        model = LocalModel(ROOT / "bge-reranker-base", kind="reranker", device="cpu")
        try:
            result = await model.infer([("自行车补胎", "自行车轮胎破了可以用补胎片修补"),
                                        ("自行车补胎", "今天的晚餐是巧克力蛋糕")])
            self.assertEqual(result.shape, (2,))
            self.assertGreater(result[0], result[1])
            for value in [[("", "正文")], [("查询", "中" * 600)], [("查询"*500, "标题"*500+"正文"*500)], ["错误"]]:
                with self.assertRaises(ValueError):
                    await model.infer(value)
        finally:
            model.close()


class FallbackTests(unittest.TestCase):
    def test_load_oom_retries_cpu_once(self):
        with patch("torch.backends.mps.is_available", return_value=True), patch("torch.mps.empty_cache"):
            model = LocalModel(ROOT / "bge-large-zh-v1.5", device="mps")
            with patch("services.rag.local_models.SentenceTransformer", side_effect=[torch.OutOfMemoryError(), Mock()]) as loader:
                model._load()
                self.assertEqual(loader.call_count, 2)
                self.assertEqual(model.device, "cpu")
                self.assertEqual(model.fallback_reason, "mps_load_out_of_memory")

    def test_cpu_and_non_oom_errors_propagate(self):
        for device, error in [("cpu", torch.OutOfMemoryError()), ("mps", RuntimeError("invalid model"))]:
            with patch("torch.backends.mps.is_available", return_value=True):
                model = LocalModel(ROOT / "bge-large-zh-v1.5", device=device)
                with patch("services.rag.local_models.SentenceTransformer", side_effect=error) as loader:
                    with self.assertRaises(RuntimeError):
                        model._load()
                    self.assertEqual(loader.call_count, 1)

    def test_explicit_unavailable_device_is_observable(self):
        with patch("torch.backends.mps.is_available", return_value=False):
            model = LocalModel(ROOT / "bge-large-zh-v1.5", device="mps")
            self.assertEqual(model.device, "cpu")
            self.assertEqual(model.fallback_reason, "mps_unavailable")


class SharedInferenceTests(unittest.IsolatedAsyncioTestCase):
    async def test_separate_instances_do_not_infer_concurrently(self):
        import threading
        import time
        active = 0
        maximum = 0
        guard = threading.Lock()
        model1 = LocalModel(ROOT / 'bge-large-zh-v1.5', device='cpu')
        model2 = LocalModel(ROOT / 'bge-large-zh-v1.5', device='cpu')
        fake = Mock(max_seq_length=512)
        fake.tokenizer.return_value = {'input_ids': [1, 2]}
        def predict(model, inputs):
            nonlocal active, maximum
            with guard:
                active += 1
                maximum = max(maximum, active)
            time.sleep(.05)
            with guard:
                active -= 1
            return np.ones((1, 1024))
        with patch.object(model1, '_load', return_value=fake), patch.object(model2, '_load', return_value=fake), \
             patch.object(model1, '_predict', side_effect=predict), patch.object(model2, '_predict', side_effect=predict):
            await asyncio.gather(model1.infer(['one']), model2.infer(['two']))
        self.assertEqual(maximum, 1)
        model1.close()
        model2.close()
