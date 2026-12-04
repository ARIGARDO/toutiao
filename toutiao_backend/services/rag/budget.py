"""Explicit application token budgeting; Agnes estimates are not exact counts."""
from dataclasses import dataclass


@dataclass(frozen=True)
class TokenEstimate:
    tokens: int
    method: str = 'utf8_bytes_plus_envelope'
    exact: bool = False


class ConservativeCounter:
    """Empirically conservative for the six observed Agnes samples, not a tokenizer."""
    def text(self, value):
        if not isinstance(value, str):
            raise ValueError('text required')
        return len(value.encode('utf-8'))

    def messages(self, messages):
        if not isinstance(messages, (list, tuple)):
            raise ValueError('message list required')
        total = 64
        for item in messages:
            if not isinstance(item, dict) or item.get('role') not in {'system','user','assistant','tool'}:
                raise ValueError('invalid message')
            total += 64 + self.text(item.get('content'))
        return TokenEstimate(total)


@dataclass(frozen=True)
class Budget:
    effective_limit: int
    fixed_tokens: int
    history_tokens: int
    evidence_tokens: int
    output_tokens: int
    safety_tokens: int
    method: str
    exact: bool


def allocate_budget(system, question, *, counter=None, model_capacity=None, output_tokens=2048,
                    safety_tokens=512, history_cap=1536, tool_schema=''):
    if not isinstance(question, str) or not question.strip():
        raise ValueError('nonempty current question required')
    if not isinstance(system, str) or not system.strip() or not isinstance(tool_schema, str):
        raise ValueError('system and tool schema must be text')
    if any(type(v) is not int or v < 0 for v in (output_tokens, safety_tokens, history_cap)) or output_tokens == 0:
        raise ValueError('invalid budget')
    if model_capacity is not None and (type(model_capacity) is not int or model_capacity <= 0):
        raise ValueError('invalid model capacity')
    counter = counter or ConservativeCounter()
    limit = min(8192, model_capacity) if model_capacity is not None else 8192
    estimate = counter.messages([{'role':'system','content':system}, {'role':'user','content':question}])
    fixed = estimate.tokens
    fixed += counter.text(tool_schema)
    available = limit - fixed - output_tokens - safety_tokens
    if available < 0:
        raise ValueError('question and reserved output exceed application budget')
    history = min(history_cap, available)
    # Standalone schema counts are not proven equivalent to provider wire formatting.
    return Budget(limit, fixed, history, available-history, output_tokens, safety_tokens,
                  estimate.method, estimate.exact and not bool(tool_schema))
