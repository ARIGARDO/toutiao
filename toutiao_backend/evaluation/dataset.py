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
    source_revision: str | None=Field(default=None,pattern=r'^[0-9a-f]{64}$')
    index_version: str | None=Field(default=None,min_length=1,max_length=120)
    source_spans: list[list[int]] | None=None

    @model_validator(mode='after')
    def bounds(self):
        if self.end<=self.start: raise ValueError('end must exceed start')
        if self.source_spans is not None:
            if len(self.source_spans)!=self.end-self.start or any(
                len(span)!=2 or any(type(x) is not int for x in span) or span[0]<0 or span[1]<=span[0]
                for span in self.source_spans):
                raise ValueError('invalid source position mapping')
            if any(current[0]<previous[0] or current[1]<previous[1]
                   for previous,current in zip(self.source_spans,self.source_spans[1:])):
                raise ValueError('source position mapping must be monotonic')
        return self


class CandidateCase(BaseModel):
    """Unreviewed inventory; unknowns stay unknown and are not training labels."""
    model_config=ConfigDict(extra='forbid',strict=True)
    candidate_id: str=Field(min_length=1,max_length=120)
    question: str=Field(min_length=1,max_length=4096)
    news_id: int=Field(gt=0)
    point_id: str=Field(min_length=1,max_length=200)
    source_revision: str=Field(pattern=r'^[0-9a-f]{64}$')
    index_version: str=Field(min_length=1,max_length=120)
    clean_start: int=Field(ge=0)
    clean_end: int=Field(gt=0)
    source_spans: list[list[int]]
    review_status: Literal['candidate','unreviewed']
    answerable: bool | Literal['unknown'] | None=None
    reference_answer: str | None=None
    event_group: str | None=None
    split: Literal['development','test'] | None=None
    grade: int | None=Field(default=None,ge=0,le=3)
    review_required: list[str]=Field(default_factory=list)

    @model_validator(mode='after')
    def valid_positions(self):
        EvidenceLabel(news_id=self.news_id,evidence_id=self.point_id,start=self.clean_start,
                      end=self.clean_end,grade=0,source_revision=self.source_revision,
                      index_version=self.index_version,source_spans=self.source_spans)
        if not self.question.strip() or not self.candidate_id.strip() or not self.index_version.strip():
            raise ValueError('blank candidate field')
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
        if self.review_status=='verified' and self.answerable and (not self.reference_answer or not self.reference_answer.strip()):
            raise ValueError('verified answerable case requires reference answer')
        if self.review_status=='verified' and not self.answerable and any(x.grade>0 for x in self.evidence):
            raise ValueError('unanswerable case cannot have relevant evidence')
        if self.review_status=='verified' and not self.answerable and self.reference_answer and self.reference_answer.strip():
            raise ValueError('unanswerable case cannot have a reference answer')
        return self


class HumanReview(BaseModel):
    """Explicit reviewer decision; validation does not prove a person inspected it."""
    model_config=ConfigDict(extra='forbid',strict=True)
    reviewer: str=Field(min_length=1,max_length=120)
    category: str=Field(min_length=1,max_length=80)
    event_group: str=Field(min_length=1,max_length=120)
    dataset_version: str=Field(min_length=1,max_length=120)
    split: Literal['development','test']
    answerable: bool
    reference_answer: str | None
    grade: int=Field(ge=0,le=3)
    time_condition: str | None=None
    source_checked: Literal[True]
    grouping_checked: Literal[True]

    @model_validator(mode='after')
    def reviewed(self):
        if not all(x.strip() for x in (self.reviewer,self.category,self.event_group,self.dataset_version)):
            raise ValueError('blank review field')
        if self.answerable and (not self.reference_answer or not self.reference_answer.strip() or self.grade==0):
            raise ValueError('answerable review requires answer and positive grade')
        if not self.answerable and self.grade!=0:
            raise ValueError('unanswerable review requires grade zero')
        if not self.answerable and self.reference_answer and self.reference_answer.strip():
            raise ValueError('unanswerable review cannot have a reference answer')
        return self


def reviewed_case(candidate, review):
    """Create a formal record only from a separately supplied explicit review."""
    candidate=CandidateCase.model_validate(candidate)
    review=HumanReview.model_validate(review)
    evidence=EvidenceLabel(news_id=candidate.news_id,evidence_id=candidate.point_id,
        start=candidate.clean_start,end=candidate.clean_end,grade=review.grade,
        source_revision=candidate.source_revision,index_version=candidate.index_version,
        source_spans=candidate.source_spans)
    return EvaluationCase(id=candidate.candidate_id,question=candidate.question,category=review.category,
        event_group=review.event_group,dataset_version=review.dataset_version,split=review.split,
        answerable=review.answerable,reference_answer=review.reference_answer,time_condition=review.time_condition,
        evidence=[evidence],review_status='verified',reviewer=review.reviewer)


def validate_dataset(cases, *, require_verified=False):
    if not cases: raise ValueError('empty dataset')
    parsed=[EvaluationCase.model_validate(item) for item in cases]
    if len({x.id for x in parsed})!=len(parsed): raise ValueError('duplicate case id')
    if len({x.dataset_version for x in parsed})!=1: raise ValueError('mixed dataset versions')
    splits={}
    index_versions=set()
    for item in parsed:
        if item.event_group in splits and splits[item.event_group]!=item.split:
            raise ValueError('event group crosses splits')
        splits[item.event_group]=item.split
        if require_verified and item.review_status!='verified': raise ValueError('unverified case')
        if require_verified and any(not e.source_revision or not e.index_version or e.source_spans is None
                                    for e in item.evidence):
            raise ValueError('verified evidence requires source revision, index version and position mapping')
        if require_verified:
            index_versions.update(e.index_version for e in item.evidence)
    if require_verified and len(index_versions)>1:
        raise ValueError('verified evidence mixes index versions')
    return parsed
