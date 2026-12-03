"""One owned local model per adapter, serialized inference and explicit CPU fallback."""
import asyncio
import gc
from pathlib import Path
import threading

import numpy as np
import torch
from sentence_transformers import CrossEncoder, SentenceTransformer

_INFERENCE_LOCK = threading.Lock()


class LocalModel:
    def __init__(self, path, *, kind="embedding", device="auto"):
        if kind not in {"embedding", "reranker"} or device not in {"auto", "mps", "cpu"}:
            raise ValueError("Invalid model kind or device")
        self.path = Path(path).resolve()
        if not (self.path / "model.safetensors").is_file():
            raise ValueError("Verified local model weights required")
        self.kind = kind
        self.device = ("mps" if torch.backends.mps.is_available() else "cpu") if device == "auto" else device
        if self.device == "mps" and not torch.backends.mps.is_available():
            self.device = "cpu"
        self._lock = threading.Lock()
        self._model = None
        self.closed = False
        self.fallback_reason = ("mps_unavailable" if device == "mps" and self.device == "cpu" else None)

    def _load(self):
        if self.closed:
            raise RuntimeError("Model is closed")
        if self._model is None:
            loader = SentenceTransformer if self.kind == "embedding" else CrossEncoder
            try:
                self._model = loader(str(self.path), device=self.device,
                                     local_files_only=True, trust_remote_code=False)
            except torch.OutOfMemoryError:
                if self.device != "mps":
                    raise
                self.device = "cpu"
                self.fallback_reason = "mps_load_out_of_memory"
                gc.collect()
                torch.mps.empty_cache()
                self._model = loader(str(self.path), device="cpu",
                                     local_files_only=True, trust_remote_code=False)
        return self._model

    @property
    def tokenizer(self):
        with self._lock:
            return self._load().tokenizer

    def _infer(self, inputs):
        if not isinstance(inputs, list) or not inputs:
            raise ValueError("A nonempty input list is required")
        with _INFERENCE_LOCK, self._lock:
            model = self._load()
            for item in inputs:
                if self.kind == "embedding":
                    if not isinstance(item, str) or not item.strip():
                        raise ValueError("Empty or invalid embedding text")
                    args = (item,)
                else:
                    if (not isinstance(item, (tuple, list)) or len(item) != 2
                            or any(not isinstance(x, str) or not x.strip() for x in item)):
                        raise ValueError("Reranker requires nonempty query/text pairs")
                    args = tuple(item)
                ids = model.tokenizer(*args, truncation=False, verbose=False)["input_ids"]
                if len(ids) > model.max_seq_length:
                    raise ValueError("Model input exceeds tokenizer limit")
            try:
                result = self._predict(model, inputs)
            except RuntimeError as error:
                if self.device != "mps" or not isinstance(error, torch.OutOfMemoryError):
                    raise
                self.fallback_reason = "mps_out_of_memory"
                self.device = "cpu"
                model.to("cpu")
                torch.mps.empty_cache()
                result = self._predict(model, inputs)
            values = np.asarray(result, dtype=np.float32)
            expected = (len(inputs), 1024) if self.kind == "embedding" else (len(inputs),)
            if values.shape != expected or not np.isfinite(values).all():
                raise RuntimeError("Invalid local model output")
            return values

    def _predict(self, model, inputs):
        if self.kind == "embedding":
            return model.encode(inputs, batch_size=16, normalize_embeddings=True,
                                show_progress_bar=False)
        return model.predict(inputs, batch_size=16, show_progress_bar=False)

    async def infer(self, inputs):
        # The thread owns the lock until completion even if its async caller is cancelled.
        return await asyncio.to_thread(self._infer, inputs)

    def close(self):
        with self._lock:
            self._model = None
            self.closed = True
            gc.collect()
            if self.device == "mps":
                torch.mps.empty_cache()
