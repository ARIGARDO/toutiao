"""Conservative optional query expansion through the existing model manager."""
from dataclasses import dataclass
import re
from pydantic import BaseModel, ConfigDict, Field


class Rewrite(BaseModel):
    model_config = ConfigDict(extra='forbid', strict=True)
    query: str = Field(min_length=1, max_length=4096)


@dataclass(frozen=True)
class QueryAnalysis:
    original: str
    query: str
    rewrite_status: str


async def analyze_query(query, *, manager=None, rewrite=False, model_id=None):
    if not isinstance(query, str) or not query.strip() or len(query) > 4096:
        raise ValueError('Query must contain 1–4096 nonblank characters')
    original = query.strip()
    if type(rewrite) is not bool:
        raise ValueError('rewrite must be boolean')
    if not rewrite:
        return QueryAnalysis(original, original, 'not_requested')
    if manager is None:
        return QueryAnalysis(original, original, 'unavailable')
    try:
        result = await manager.structured([
            {'role': 'system', 'content': '在保留用户原始问题完整连续文本的前提下，可增加检索关键词；不要删除实体、数字、范围或时间。只返回结构化结果。'},
            {'role': 'user', 'content': original}], Rewrite, model_id=model_id)
        value = Rewrite.model_validate(result.structured).query.strip()
        # An additive-only contract gives a deterministic safety guard for unknown entities.
        extra = value.replace(original, '', 1)
        added_terms = re.findall(r'[A-Za-z0-9]+(?:[._-][A-Za-z0-9]+)*', extra)
        if (original not in value or len(value) > 4096
                or any(term.lower() not in original.lower() for term in added_terms)
                or any(word in extra for word in ('不是', '不含', '排除', '仅限', '除了', '以外'))):
            return QueryAnalysis(original, original, 'rejected_constraints')
        return QueryAnalysis(original, value, 'rewritten' if value != original else 'unchanged')
    except Exception:
        return QueryAnalysis(original, original, 'failed')
