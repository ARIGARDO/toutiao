"""Schema validation for candidate annotations; no implicit verification."""
from typing import Literal
from pydantic import BaseModel, ConfigDict, Field, model_validator


class EvidenceLabel(BaseModel):
    model_config=ConfigDict(extra='forbid',strict=True)
    news_id: int=Field(gt=0)
    evidence_id: str=Field(min_length=1,max_length=200)
    start: int=Field(ge=0)
    end: int=Field(gt=0)
    grade: int=Field(ge=0,le=3)

    @model_validator(mode='after')
    def bounds(self):
        if self.end<=self.start: raise ValueError('end must exceed start')
        return self


class ConversationTurn(BaseModel):
    model_config=ConfigDict(extra='forbid',strict=True)
    question: str=Field(min_length=1,max_length=4096)
    reference_answer: str | None=None
    answerable: bool

    @model_validator(mode='after')
    def nonblank_question(self):
        if not self.question.strip(): raise ValueError('blank turn question')
        return self


class EvaluationCase(BaseModel):
    model_config=ConfigDict(extra='forbid',strict=True)
    id: str=Field(min_length=1,max_length=120)
    question: str=Field(min_length=1,max_length=4096)
    category: str=Field(min_length=1,max_length=80)
    event_group: str=Field(min_length=1,max_length=120)
    dataset_version: str=Field(min_length=1,max_length=120)
    split: Literal['development','test']
    answerable: bool
    reference_answer: str | None=None
    time_condition: str | None=None
    evidence: list[EvidenceLabel]
    turns: list[ConversationTurn]=Field(default_factory=list,max_length=100)
    review_status: Literal['candidate','verified']='candidate'
    reviewer: str | None=None

    @model_validator(mode='after')
    def check(self):
        if not all(s.strip() for s in (self.id,self.question,self.category,self.event_group,self.dataset_version)):
            raise ValueError('blank fields are invalid')
        ids=[x.evidence_id for x in self.evidence]
        if len(ids)!=len(set(ids)): raise ValueError('duplicate evidence id')
        if self.review_status=='verified' and (not self.reviewer or not self.reviewer.strip()):
            raise ValueError('verified cases require reviewer identity')
        if self.review_status=='verified' and self.answerable and not any(x.grade>0 for x in self.evidence):
            raise ValueError('verified answerable case requires relevant evidence')
        if self.review_status=='verified' and not self.answerable and any(x.grade>0 for x in self.evidence):
            raise ValueError('unanswerable case cannot have relevant evidence')
        return self


def validate_dataset(cases, *, require_verified=False):
    if not cases: raise ValueError('empty dataset')
    parsed=[EvaluationCase.model_validate(item) for item in cases]
    if len({x.id for x in parsed})!=len(parsed): raise ValueError('duplicate case id')
    if len({x.dataset_version for x in parsed})!=1: raise ValueError('mixed dataset versions')
    splits={}
    for item in parsed:
        if item.event_group in splits and splits[item.event_group]!=item.split:
            raise ValueError('event group crosses splits')
        splits[item.event_group]=item.split
        if require_verified and item.review_status!='verified': raise ValueError('unverified case')
    return parsed
