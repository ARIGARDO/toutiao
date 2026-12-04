import unittest
from datetime import datetime
from types import SimpleNamespace
from unittest.mock import AsyncMock
from qdrant_client import models
from services.rag.context import ContextBuilder, _merged
from services.rag.news_loader import project_news


class FakeClient:
    def __init__(self, points):
        self.points=points
    def scroll(self, collection, *, scroll_filter, **kwargs):
        def allowed(point, criteria):
            for rule in criteria.must:
                if isinstance(rule,models.Filter):
                    if not allowed(point,rule): return False
                elif isinstance(rule,models.HasIdCondition):
                    if point.id not in rule.has_id: return False
                elif isinstance(rule,models.FieldCondition):
                    value=point.payload.get(rule.key)
                    if isinstance(rule.match,models.MatchValue) and value!=rule.match.value: return False
                    if isinstance(rule.match,models.MatchAny) and value not in rule.match.any: return False
            return True
        return [point for point in self.points if allowed(point,scroll_filter)],None


class ContextTests(unittest.IsolatedAsyncioTestCase):
    async def test_short_and_long_neighbor_scoped_and_budgeted(self):
        source='<p>甲公司2024年A123发布。</p><p>' + ('后续事实123。'*60) + '</p>'
        doc=project_news(SimpleNamespace(id=1,title='自编标题',content=source,category_id=1,
                                         publish_time=datetime(2024,1,1),author=None))
        points=[]
        for i,(start,end) in enumerate(((0,100),(80,200),(190,300),(290,len(doc.clean.text)))):
            points.append(SimpleNamespace(id=f'id{i}',payload={'news_id':1,'source_revision':doc.revision,
                'chunk_index':i,'clean_start':start,'clean_end':end}))
        foreign=SimpleNamespace(id='foreign',payload={'news_id':2,'source_revision':'x',
            'chunk_index':1,'clean_start':0,'clean_end':10})
        indexer=SimpleNamespace(store=SimpleNamespace(collection='synthetic',client=FakeClient(points+[foreign])),
            valid_points=AsyncMock(side_effect=lambda values: values),
            source=SimpleNamespace(read_many=AsyncMock(return_value={1:doc})))
        criteria=models.Filter(must=[models.FieldCondition(key='news_id',match=models.MatchValue(value=1))])
        builder=ContextBuilder(indexer,short_limit=50)
        result=await builder.build([{'id':'id1'},{'id':'foreign'}],criteria=criteria,budget=5000)
        self.assertEqual(len(result),1)
        self.assertEqual((result[0].start,result[0].end),(0,300))
        self.assertEqual(result[0].text,doc.clean.text[:300])
        self.assertEqual(result[0].source_spans,doc.clean.spans[:300])
        limited=await builder.build([{'id':'id1'}],criteria=criteria,budget=180)
        self.assertTrue(limited[0].truncated)
        self.assertLess(limited[0].end,300)
        self.assertEqual(limited[0].text,doc.clean.text[:limited[0].end])
        short=await ContextBuilder(indexer,short_limit=5000).build([{'id':'id1'}],budget=5000)
        self.assertEqual(short[0].text,doc.clean.text)
        self.assertEqual(await builder.build([{'id':'id1'}],budget=0),[])

    async def test_invalid_and_merge(self):
        self.assertEqual(_merged([(0,4,'a'),(3,7,'b'),(9,10,'c')])[0][:2],[0,7])
        with self.assertRaises(ValueError):
            ContextBuilder(None,short_limit=0)
        with self.assertRaises(ValueError):
            await ContextBuilder(None).build([{}],budget=100)
