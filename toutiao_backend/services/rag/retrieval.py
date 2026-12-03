"""Qdrant retrieval primitives sharing S02's physical index and model adapter."""
import asyncio
import re
from qdrant_client import models


class SearchBranches:
    """Two logical branches; identifier and Chinese fields form one lexical branch."""

    def __init__(self, store, embedding):
        self.store = store
        self.embedding = embedding

    @staticmethod
    def validate(query, limit):
        if not isinstance(query, str) or not query.strip() or len(query) > 4096:
            raise ValueError("Query must contain 1–4096 nonblank characters")
        if type(limit) is not int or not 1 <= limit <= 30:
            raise ValueError("Candidate limit must be an integer in 1–30")

    @staticmethod
    def lexical_prefetch(query, criteria, limit):
        text = models.Prefetch(query=models.TextQuery(text=query), using="text",
                               filter=criteria, limit=limit)
        identifiers = re.findall(r"[A-Za-z0-9]+(?:[._-][A-Za-z0-9]+)*", query)
        if not identifiers:
            return text
        identifier_query = models.Prefetch(query=models.TextQuery(text=" ".join(identifiers)),
                                           using="identifiers", filter=criteria, limit=limit)
        return models.Prefetch(prefetch=[text, identifier_query],
                               query=models.FusionQuery(fusion=models.Fusion.RRF),
                               filter=criteria, limit=limit)

    async def dense(self, query, *, criteria=None, limit=30):
        self.validate(query, limit)
        await asyncio.to_thread(self.store.check_active)
        vector = (await self.embedding.infer([query]))[0].tolist()
        result = await asyncio.to_thread(self.store.client.query_points, self.store.collection,
                                         query=vector, query_filter=criteria, limit=limit,
                                         with_payload=True)
        await asyncio.to_thread(self.store.check_active)
        return result.points

    async def lexical(self, query, *, criteria=None, limit=30):
        self.validate(query, limit)
        await asyncio.to_thread(self.store.check_active)
        branch = self.lexical_prefetch(query, criteria, limit)
        if branch.prefetch:
            result = await asyncio.to_thread(self.store.client.query_points, self.store.collection,
                                             prefetch=branch.prefetch, query=branch.query,
                                             query_filter=criteria, limit=limit, with_payload=True)
        else:
            result = await asyncio.to_thread(self.store.client.query_points, self.store.collection,
                                             query=branch.query, using=branch.using,
                                             query_filter=criteria, limit=limit, with_payload=True)
        await asyncio.to_thread(self.store.check_active)
        return result.points
