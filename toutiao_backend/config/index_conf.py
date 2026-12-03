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
