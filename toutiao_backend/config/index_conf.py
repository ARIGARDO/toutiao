"""Index process configuration reuses backend database/environment setup."""
from pathlib import Path
import hashlib
import json
from pydantic import BaseModel, ConfigDict, Field


class IndexSettings(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)
    qdrant_url: str = "http://127.0.0.1:16333"
    alias: str = Field(default="news_chunks", pattern=r"^[a-z][a-z0-9_]{0,59}$")
    version: str = Field(pattern=r"^[a-z][a-z0-9_]{0,59}$")
    embedding_path: Path
    model_manifest: Path
    reranker_path: Path | None = None  # None permits the temporary legacy migration path.
    legacy_manifest: Path | None = None
    device: str = Field(default="auto", pattern=r"^(auto|mps|cpu)$")

    def identity(self):
        manifest = json.loads(self.model_manifest.read_text())
        embedding = next(item for item in manifest if item["model"] == "BAAI/bge-large-zh-v1.5")
        for relative, expected in embedding["sha256"].items():
            path = self.embedding_path / relative
            with path.open("rb") as file:
                actual = hashlib.file_digest(file, "sha256").hexdigest()
            if actual != expected:
                raise ValueError("Embedding artifact differs from locked manifest")
        legacy_hash = hashlib.sha256(self.legacy_manifest.read_bytes()).hexdigest() if self.legacy_manifest else None
        return hashlib.sha256(json.dumps({
            "embedding": embedding, "chunks": [256, 48, 512], "cleaner": "source-spans-v2",
            "legacy_time_map": legacy_hash, "lexical": "ascii-identifiers-v2", "time": "unix_timestamp-to-utc/v1"
        }, sort_keys=True).encode()).hexdigest()


def resolve_reranker_path(config, legacy_path=None):
    """Prefer JSON; legacy is accepted only when it does not conflict."""
    import warnings
    configured = getattr(config, "reranker_path", None)
    if configured and legacy_path and Path(configured).resolve() != Path(legacy_path).resolve():
        raise ValueError("Conflicting reranker paths: migrate to index JSON and remove the legacy setting")
    if configured:
        return Path(configured)
    if legacy_path:
        warnings.warn("Legacy reranker path is deprecated; add reranker_path to index JSON", FutureWarning, stacklevel=2)
        return Path(legacy_path)
    raise ValueError("Missing reranker_path in index configuration")
