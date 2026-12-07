"""Small shared-budget structured judge; no provider setup or persistence."""
from pydantic import BaseModel, ConfigDict, Field
from .budget_guard import MeteredManager


class JudgeDecision(BaseModel):
    model_config=ConfigDict(extra='forbid',strict=True)
    supported: bool
    reason: str=Field(min_length=1,max_length=1000)


class MeteredJudge:
    def __init__(self,manager):
        if not isinstance(manager,MeteredManager): raise ValueError('shared metered manager required')
        self.manager=manager

    async def score(self, *, question, response, contexts, c65_confirmed, human_review_confirmed,
                    cost_authorized, model_id=None):
        raise PermissionError('judge disabled until Redis admission is integrated')
