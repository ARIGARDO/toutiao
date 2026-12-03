"""Versioned Qdrant collections over the S01 verified native API."""
import math
import re
from uuid import NAMESPACE_URL, uuid5
from qdrant_client import QdrantClient, models


class VectorStore:
    def __init__(self, url, version, *, identity, alias="news_chunks"):
        if not all(isinstance(x, str) and re.fullmatch(r"[a-z][a-z0-9_]{0,79}", x)
                   for x in (version, alias)):
            raise ValueError("Invalid index name")
        if not isinstance(identity, str) or not identity.strip():
            raise ValueError("Model/chunking identity required")
        self.identity = identity
        self.collection = f"{alias}_{version}"
        self.version = version
        self.alias = alias
        self.client = QdrantClient(url=url, timeout=30)

    def close(self):
        self.client.close()

    def create(self):
        self.client.create_collection(
            self.collection, vectors_config=models.VectorParams(size=1024, distance=models.Distance.COSINE),
            metadata={"pipeline_identity": self.identity})
        for field, schema in [
            ("text", models.TextIndexParams(type=models.TextIndexType.TEXT,
                                           tokenizer=models.TokenizerType.MULTILINGUAL, scoring=True)),
            ("identifiers", models.TextIndexParams(type=models.TextIndexType.TEXT,
                                                  tokenizer=models.TokenizerType.WORD, scoring=True)),
            ("news_id", models.PayloadSchemaType.INTEGER),
            ("category_id", models.PayloadSchemaType.INTEGER),
            ("publish_time", models.PayloadSchemaType.DATETIME),
            ("source_revision", models.PayloadSchemaType.KEYWORD),
            ("index_version", models.PayloadSchemaType.KEYWORD),
        ]:
            self.client.create_payload_index(self.collection, field, schema, wait=True)

    def verify(self):
        info = self.client.get_collection(self.collection)
        if info.config.metadata != {"pipeline_identity": self.identity}:
            raise ValueError("Model/chunking identity does not match collection")
        config = info.config.params.vectors
        if not isinstance(config, models.VectorParams) or config.size != 1024 or config.distance != models.Distance.COSINE:
            raise ValueError("Incompatible physical index configuration")

    @staticmethod
    def lexical_text(value):
        # Keep numeric/model boundaries searchable when directly adjacent to Han text.
        return re.sub(r"([A-Za-z0-9]+(?:[._-][A-Za-z0-9]+)*)", r" \1 ", value)

    def write(self, document, chunks, vectors):
        if len(chunks) != len(vectors):
            raise ValueError("Chunk/vector count mismatch")
        points = []
        for chunk, vector in zip(chunks, vectors):
            if len(vector) != 1024 or not all(math.isfinite(float(v)) for v in vector):
                raise ValueError("Vector must contain 1024 finite values")
            point_id = str(uuid5(NAMESPACE_URL,
                                f"{self.collection}:{document.news_id}:{document.revision}:{chunk.index}:{chunk.revision}"))
            payload = dict(news_id=document.news_id, chunk_index=chunk.index, title=document.title,
                           text=self.lexical_text(chunk.encoded_text), encoded_text=chunk.encoded_text,
                           lexical_revision="ascii-identifiers-v2",
                           identifiers=" ".join(re.findall(r"[A-Za-z0-9]+(?:[._-][A-Za-z0-9]+)*", chunk.encoded_text)),
                           body=chunk.text, raw=document.raw,
                           clean_start=chunk.start, clean_end=chunk.end,
                           source_spans=chunk.source_spans, category_id=document.category_id,
                           publish_time=document.publish_time.isoformat() if document.publish_time else None,
                           author=document.author, source_revision=document.revision,
                           content_hash=document.revision, index_version=self.version,
                           chunk_revision=chunk.revision, pipeline_identity=self.identity)
            points.append(models.PointStruct(id=point_id, vector=list(map(float, vector)), payload=payload))
        for offset in range(0, len(points), 128):
            self.client.upsert(self.collection, points[offset:offset + 128], wait=True)
        return len(points)

    @staticmethod
    def news_filter(news_id):
        return models.Filter(must=[models.FieldCondition(key="news_id", match=models.MatchValue(value=news_id))])

    def delete_news(self, news_id, *, except_revision=None):
        criteria = self.news_filter(news_id)
        if except_revision:
            criteria.must_not = [models.FieldCondition(key="source_revision",
                                                      match=models.MatchValue(value=except_revision))]
        self.client.delete(self.collection, models.FilterSelector(filter=criteria), wait=True)

    def count_news(self, news_id, revision=None):
        criteria = self.news_filter(news_id)
        if revision:
            criteria.must.append(models.FieldCondition(key="source_revision",
                                                       match=models.MatchValue(value=revision)))
        return self.client.count(self.collection, count_filter=criteria, exact=True).count

    def activate(self):
        self.verify()
        aliases = self.client.get_aliases().aliases
        actions = []
        if any(item.alias_name == self.alias for item in aliases):
            actions.append(models.DeleteAliasOperation(delete_alias=models.DeleteAlias(alias_name=self.alias)))
        actions.append(models.CreateAliasOperation(create_alias=models.CreateAlias(
            collection_name=self.collection, alias_name=self.alias)))
        self.client.update_collection_aliases(actions)

    def check_active(self):
        target = next((item.collection_name for item in self.client.get_aliases().aliases
                       if item.alias_name == self.alias), None)
        if target != self.collection:
            raise ValueError("Active alias does not match model/index version")
        self.verify()
