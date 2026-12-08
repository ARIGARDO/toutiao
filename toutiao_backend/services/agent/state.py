"""最小任务状态：只保留任务约束、必要证据引用与工具轨迹。"""
from typing import Literal, TypedDict


class ToolCallRecord(TypedDict, total=False):
    tool: str
    args: dict
    status: str          # ok / error / duplicate / rejected
    error_code: str
    evidence_ids: list[str]
    summary: str
    elapsed: float


class AgentState(TypedDict, total=False):
    task_id: str
    user_id: int
    question: str
    news_id: int | None
    category_id: int | None
    publication_scope: object | None
    coverage_warning: dict | None
    mode: Literal['auto', 'manual']
    messages: list[dict]        # 仅系统/用户/工具观察摘要，不含完整工具原文
    task_plan: dict
    observations: list[dict]
    statistics: list[str]      # deterministic results retained for the final response
    evidence: list[dict]        # 去重后的证据条目（含索引点与 payload 摘要）
    tool_trace: list[ToolCallRecord]
    pending_calls: list[dict]
    decisions: int
    tool_calls: int
    searches: int
    input_tokens: int
    output_tokens: int
    status: str                 # running / completed / partial / insufficient / budget_exhausted / error / cancelled
    next: str                   # act / answer
    answer: str
    citations: list[dict]
    error: str | None
    route_reason: str
    upgrade_used: bool


MAX_EVIDENCE = 12
MAX_TRACE = 12
MAX_MESSAGES = 12


def bounded_messages(messages):
    """Keep the system prompt plus the most recent observations."""
    if not isinstance(messages, list):
        raise ValueError('messages must be a list')
    if len(messages) <= MAX_MESSAGES:
        return messages
    system = [m for m in messages if m.get('role') == 'system'][:1]
    return system + messages[-(MAX_MESSAGES - len(system)):]


def merge_evidence(existing, incoming):
    """Deduplicate by point id, keeping the first occurrence and a bounded list."""
    seen = {item.get('id') for item in existing}
    merged = list(existing)
    for item in incoming:
        if item.get('id') in seen:
            continue
        merged.append(item)
        seen.add(item.get('id'))
        if len(merged) >= MAX_EVIDENCE:
            break
    return merged
