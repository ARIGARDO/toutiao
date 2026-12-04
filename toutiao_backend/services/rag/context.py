"""Expand validated indexed news into source-positioned, budgeted evidence."""
import asyncio
import json
from dataclasses import dataclass
from qdrant_client import models
from .budget import ConservativeCounter


@dataclass(frozen=True)
class ContextSpan:
    news_id: int
    title: str
    publish_time: str | None
    revision: str
    start: int
    end: int
    text: str
    source_spans: tuple
    point_ids: tuple
    truncated: bool


def _merged(intervals):
    result=[]
    for start,end,point_id in sorted(intervals):
        if result and start <= result[-1][1]:
            result[-1][1]=max(result[-1][1],end)
            result[-1][2].add(str(point_id))
        else:
            result.append([start,end,{str(point_id)}])
    return result


class ContextBuilder:
    def __init__(self, indexer, *, counter=None, short_limit=512):
        if type(short_limit) is not int or short_limit <= 0:
            raise ValueError('short_limit must be positive')
        self.indexer=indexer
        self.counter=counter or ConservativeCounter()
        self.short_limit=short_limit

    async def _scroll(self, criteria):
        store=self.indexer.store
        offset=None; points=[]
        while True:
            page,offset=await asyncio.to_thread(store.client.scroll,store.collection,
                scroll_filter=criteria,offset=offset,limit=128,with_payload=True,with_vectors=False)
            points.extend(page)
            if offset is None:
                return points

    async def build(self, evidence, *, criteria=None, budget):
        if not isinstance(evidence,list) or type(budget) is not int or budget < 0:
            raise ValueError('invalid evidence or budget')
        if not evidence or budget == 0:
            return []
        ids=[]
        for item in evidence:
            if not isinstance(item,dict) or not isinstance(item.get('id'),str):
                raise ValueError('invalid evidence id')
            if item['id'] not in ids:
                ids.append(item['id'])
        if len(ids)>20:
            raise ValueError('too many candidate points')
        must=[models.HasIdCondition(has_id=ids)]
        if criteria is not None:
            must.append(criteria)
        original=await self.indexer.valid_points(await self._scroll(models.Filter(must=must)))
        by_id={str(point.id):point for point in original}
        ordered=[by_id[key] for key in ids if key in by_id]
        documents=await self.indexer.source.read_many(sorted({p.payload['news_id'] for p in ordered}))
        emitted=[]; seen=set(); remaining=budget
        for point in ordered:
            payload=point.payload; news_id=payload['news_id']
            document=documents.get(news_id)
            if document is None or document.revision != payload['source_revision']:
                continue
            if news_id in seen:
                continue
            seen.add(news_id)
            if self.counter.text(document.clean.text) <= self.short_limit:
                intervals=[[0,len(document.clean.text),{str(point.id)}]]
            else:
                indices={p.payload['chunk_index'] for p in ordered
                         if p.payload['news_id']==news_id and p.payload['source_revision']==document.revision}
                neighbor_indices=sorted({n for i in indices for n in (i-1,i,i+1) if n>=0})
                rules=[models.FieldCondition(key='news_id',match=models.MatchValue(value=news_id)),
                       models.FieldCondition(key='source_revision',match=models.MatchValue(value=document.revision)),
                       models.FieldCondition(key='chunk_index',match=models.MatchAny(any=neighbor_indices))]
                if criteria is not None:
                    rules.append(criteria)
                neighbors=await self.indexer.valid_points(await self._scroll(models.Filter(must=rules)))
                intervals=_merged([(p.payload['clean_start'],p.payload['clean_end'],p.id) for p in neighbors])
            for start,end,point_ids in intervals:
                if not 0 <= start < end <= len(document.clean.text):
                    raise ValueError('invalid source interval')
                date=document.publish_time.isoformat() if document.publish_time else None
                # This exact representation is the text intended for the generation prompt.
                def charge(stop):
                    # Reserve a label at least as long as any permitted registry label.
                    value={'label':'E100','title':document.title,'publish_time':date,'text':document.clean.text[start:stop]}
                    return self.counter.text(json.dumps(value,ensure_ascii=False)) + 64
                low,high=start,end
                while low < high:
                    mid=(low+high+1)//2
                    if charge(mid)<=remaining:
                        low=mid
                    else:
                        high=mid-1
                if low==start:
                    return emitted
                span=ContextSpan(news_id,document.title,date,document.revision,start,low,
                    document.clean.text[start:low],document.clean.spans[start:low],tuple(sorted(point_ids)),low<end)
                emitted.append(span)
                remaining-=charge(low)
                if low<end:
                    return emitted
        return emitted
