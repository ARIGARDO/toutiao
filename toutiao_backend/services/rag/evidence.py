"""Only current, scoped original source spans may become citable evidence."""
import asyncio
import json
import re
from dataclasses import dataclass
from qdrant_client import models
from .budget import ConservativeCounter
from .context import ContextBuilder


@dataclass(frozen=True)
class Evidence:
    label: str
    news_id: int
    title: str
    publish_time: str | None
    text: str
    start: int
    end: int
    source_spans: tuple
    source_revision: str
    point_ids: tuple
    detail_path: str


class EvidenceRegistry:
    def __init__(self, items):
        self.items=tuple(items)
        self.by_label={item.label:item for item in self.items}

    @classmethod
    async def register(cls,indexer,spans,*,criteria=None,budget,counter=None):
        if not isinstance(spans,(tuple,list)) or len(spans)>100 or type(budget) is not int or budget<0:
            raise ValueError('invalid evidence or budget')
        counter=counter or ConservativeCounter()
        if not spans or budget==0:
            return cls(())
        point_ids=list(dict.fromkeys(point for span in spans for point in span.point_ids))
        if len(point_ids)>100:
            raise ValueError('too many evidence points')
        rules=[models.HasIdCondition(has_id=point_ids)]
        if criteria is not None: rules.append(criteria)
        builder=ContextBuilder(indexer,counter=counter)
        valid=await indexer.valid_points(await builder._scroll(models.Filter(must=rules)))
        valid_by_id={str(p.id):p for p in valid}
        docs=await indexer.source.read_many(sorted({span.news_id for span in spans}))
        items=[]; remaining=budget
        for span in spans:
            if not span.point_ids or any(str(id_) not in valid_by_id for id_ in span.point_ids):
                continue
            doc=docs.get(span.news_id)
            points=[valid_by_id[str(id_)] for id_ in span.point_ids]
            if (doc is None or doc.revision!=span.revision or not 0<=span.start<span.end<=len(doc.clean.text)
                    or span.title!=doc.title or span.text!=doc.clean.text[span.start:span.end]
                    or span.source_spans!=doc.clean.spans[span.start:span.end]
                    or any(p.payload.get('news_id')!=span.news_id or p.payload.get('source_revision')!=span.revision for p in points)):
                continue
            # Full short documents may extend beyond their one retrieved chunk.
            if counter.text(doc.clean.text)>512:
                intervals=sorted((p.payload['clean_start'],p.payload['clean_end']) for p in points)
                covered=span.start
                for start,end in intervals:
                    if start>covered: break
                    if end>covered: covered=end
                if covered<span.end: continue
            label=f'E{len(items)+1}'
            date=doc.publish_time.isoformat() if doc.publish_time else None
            payload={'label':label,'title':doc.title,'publish_time':date,'text':span.text}
            cost=counter.text(json.dumps(payload,ensure_ascii=False))+64
            if cost>remaining: continue
            remaining-=cost
            items.append(Evidence(label,span.news_id,doc.title,date,span.text,span.start,span.end,
                         span.source_spans,span.revision,tuple(span.point_ids),f'/news/detail/{span.news_id}'))
        await asyncio.to_thread(indexer.store.check_active)
        return cls(items)

    def prompt_evidence(self):
        return [{'label':item.label,'title':item.title,'publish_time':item.publish_time,'text':item.text}
                for item in self.items]

    def check(self,answer):
        if not isinstance(answer,str): raise ValueError('answer must be text')
        used=[]; invalid=[]
        def replace(match):
            raw=match.group(0)
            canonical=re.fullmatch(r'\[(E[1-9]\d*)\]',raw)
            label=canonical.group(1) if canonical else raw
            if label not in self.by_label:
                invalid.append(label)
                return '（未标注来源）'
            if label not in used: used.append(label)
            return match.group(0)
        # Only exact [E1] syntax is a citation; malformed and linked forms cannot
        # be turned into trusted cards or user-controlled links downstream.
        clean=re.sub(r'!?(?:\[E[^\]\n]{0,40}\]|［E[^］\n]{0,40}］)'
                     r'(?:\([^\n)]*\)|\[[^\]\n]{0,80}\]|:[^\n]*)?',replace,answer)
        return {'answer':clean,'citations':[self.by_label[label] for label in used],
                'invalid_citations':invalid}
