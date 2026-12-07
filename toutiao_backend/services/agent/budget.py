"""任务级预算：决策、工具、检索、Token 与墙钟时间。"""
from dataclasses import dataclass, field
from time import monotonic


class BudgetExhausted(RuntimeError):
    def __init__(self, reason):
        self.reason = reason
        super().__init__(reason)


@dataclass
class TaskBudget:
    max_decisions: int = 6
    max_tool_calls: int = 8
    max_searches: int = 4
    max_seconds: float = 180.0
    max_tokens: int = 262144
    per_call_tokens: int = 32768
    final_reserve_tokens: int = 8192
    decisions: int = 0
    tool_calls: int = 0
    searches: int = 0
    input_tokens: int = 0
    output_tokens: int = 0
    started: float = field(default_factory=monotonic)

    def __post_init__(self):
        for name in ('max_decisions', 'max_tool_calls', 'max_searches', 'max_tokens',
                     'per_call_tokens', 'final_reserve_tokens'):
            value = getattr(self, name)
            if type(value) is not int or value <= 0:
                raise ValueError(f'invalid {name}')
        if not isinstance(self.max_seconds, (int, float)) or self.max_seconds <= 0:
            raise ValueError('invalid max_seconds')

    # -- time -------------------------------------------------------------
    def elapsed(self):
        return monotonic() - self.started

    def remaining_seconds(self):
        return max(0.0, self.max_seconds - self.elapsed())

    def check_time(self):
        if self.remaining_seconds() <= 0:
            raise BudgetExhausted('time_exhausted')

    # -- counters ---------------------------------------------------------
    def can_decide(self):
        return self.decisions < self.max_decisions

    def can_call_tool(self, tool):
        if self.tool_calls >= self.max_tool_calls:
            return False
        if tool == 'search_news' and self.searches >= self.max_searches:
            return False
        return True

    def record_decision(self, *, input_tokens=0, output_tokens=0):
        self.check_time()
        if not self.can_decide():
            raise BudgetExhausted('decision_limit')
        self.decisions += 1
        self.record_tokens(input_tokens=input_tokens, output_tokens=output_tokens)

    def record_tool_call(self, tool):
        self.check_time()
        if not self.can_call_tool(tool):
            raise BudgetExhausted('tool_limit' if tool != 'search_news' else 'search_limit')
        self.tool_calls += 1
        if tool == 'search_news':
            self.searches += 1

    def record_tokens(self, *, input_tokens=0, output_tokens=0):
        for value in (input_tokens, output_tokens):
            if type(value) is not int or value < 0:
                raise ValueError('invalid token usage')
        self.input_tokens += input_tokens
        self.output_tokens += output_tokens
        if self.input_tokens + self.output_tokens > self.max_tokens:
            raise BudgetExhausted('token_limit')

    def answer_available(self):
        """Whether a final answer call is still affordable inside the task token cap."""
        used = self.input_tokens + self.output_tokens
        return used + self.final_reserve_tokens <= self.max_tokens

    def snapshot(self):
        return {'decisions': self.decisions, 'tool_calls': self.tool_calls, 'searches': self.searches,
                'input_tokens': self.input_tokens, 'output_tokens': self.output_tokens,
                'elapsed_seconds': round(self.elapsed(), 3),
                'limits': {'decisions': self.max_decisions, 'tool_calls': self.max_tool_calls,
                           'searches': self.max_searches, 'seconds': self.max_seconds,
                           'tokens': self.max_tokens}}
