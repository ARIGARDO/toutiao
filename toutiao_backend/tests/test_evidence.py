import unittest
from dataclasses import replace
from datetime import datetime
from types import SimpleNamespace
from unittest.mock import AsyncMock
from qdrant_client import models
from services.rag.news_loader import project_news
from services.rag.context import ContextBuilder
from services.rag.evidence import EvidenceRegistry
from tests.test_context import FakeClient


class EvidenceTests(unittest.IsolatedAsyncioTestCase):
    async def test_only_scoped_current_original_spans_are_registered(self):
        doc=project_news(SimpleNamespace(id=1,title='测试标题',content='<p>2024年事件。</p>',category_id=1,
                                         publish_time=datetime(2024,1,1),author=None))
        point=SimpleNamespace(id='point1',payload={'news_id':1,'source_revision':doc.revision,
            'chunk_index':0,'clean_start':0,'clean_end':len(doc.clean.text)})
        indexer=SimpleNamespace(store=SimpleNamespace(collection='test',client=FakeClient([point]),check_active=lambda:None),
            valid_points=AsyncMock(side_effect=lambda points:points),
            source=SimpleNamespace(read_many=AsyncMock(return_value={1:doc})))
        builder=ContextBuilder(indexer)
        spans=await builder.build([{'id':'point1'}],budget=1000)
        registry=await EvidenceRegistry.register(indexer,spans,budget=1000)
        self.assertEqual(len(registry.items),1)
        self.assertEqual(registry.items[0].label,'E1')
        self.assertEqual(registry.items[0].detail_path,'/news/detail/1')
        self.assertEqual(registry.items[0].source_revision,doc.revision)
        result=registry.check('事实[E1]，伪造[E2]，重复[E1]。')
        self.assertEqual(len(result['citations']),1)
        self.assertEqual(result['invalid_citations'],['E2'])
        self.assertNotIn('[E2]',result['answer'])
        malformed=registry.check('非法[E-1] [Efoo] [E1,E2] [E01] ［E1］ [E1](https://invalid.test) 普通[注释]')
        self.assertEqual(len(malformed['invalid_citations']),6)
        self.assertEqual(malformed['citations'],[])
        self.assertIn('普通[注释]',malformed['answer'])
        self.assertNotIn('https://invalid.test',malformed['answer'])
        linked=registry.check('[E1][evil] ![E1] [E1]: https://invalid.test\n[evil]: https://invalid.test')
        self.assertEqual(len(linked['invalid_citations']),3)
        self.assertEqual(linked['citations'],[])
        for target in ('/relative-path','javascript:alert(1)','ftp://example.test'):
            self.assertEqual(len(registry.check('[E1]: '+target)['invalid_citations']),1)
        foreign=models.Filter(must=[models.FieldCondition(key='news_id',match=models.MatchValue(value=2))])
        self.assertEqual((await EvidenceRegistry.register(indexer,spans,criteria=foreign,budget=1000)).items,())
        self.assertEqual((await EvidenceRegistry.register(indexer,[replace(spans[0],text='伪造')],budget=1000)).items,())
        changed=replace(doc,revision='f'*64)
        indexer.source.read_many.return_value={1:changed}
        self.assertEqual((await EvidenceRegistry.register(indexer,spans,budget=1000)).items,())
