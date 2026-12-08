import unittest
from datetime import datetime, timezone
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch
from services.agent.catalog import build_catalog
from services.rag.news_loader import project_news


def document(i, category=7, text=None):
    return project_news(SimpleNamespace(id=i,title=f'新闻{i}',content=text or f'这是第{i}条新闻。补充内容。',
        category_id=category,publish_time=datetime(2024,1,1,tzinfo=timezone.utc),author=None))

class CatalogTests(unittest.IsolatedAsyncioTestCase):
    async def test_fifty_items_are_individually_cited_and_scoped(self):
        rows={'category_id':7,'name':'科技','total':50,'ids':list(range(1,51))}
        source=SimpleNamespace(read_many=AsyncMock(return_value={i:document(i) for i in rows['ids']}))
        context=MagicMock(); context.__aenter__=AsyncMock(return_value=object()); context.__aexit__=AsyncMock(return_value=None)
        with patch('services.agent.catalog.get_category_catalog',new=AsyncMock(return_value=rows)) as query:
            result=await build_catalog(lambda:context,source,category_name='科技')
        self.assertEqual(result['status'],'complete')
        self.assertEqual(len(result['citations']),50)
        self.assertIn('共 50 条',result['answer'])
        self.assertIn('第 1—50 条',result['answer'])
        self.assertIn('[E50]',result['answer'])
        self.assertFalse(result['has_more'])
        self.assertEqual(query.await_args.kwargs['category_name'],'科技')
        self.assertEqual(source.read_many.await_count,2)
        self.assertEqual(result['citations'][0].text,'这是第1条新闻。')

    async def test_detail_paginates_and_stale_documents_are_excluded(self):
        rows={'category_id':7,'name':'科技','total':51,'ids':[11,12]}
        source=SimpleNamespace(read_many=AsyncMock(side_effect=[{11:document(11),12:document(12)},
                                                                {11:document(11),12:document(12,category=2)}]))
        context=MagicMock(); context.__aenter__=AsyncMock(return_value=object()); context.__aexit__=AsyncMock(return_value=None)
        with patch('services.agent.catalog.get_category_catalog',new=AsyncMock(return_value=rows)) as query:
            result=await build_catalog(lambda:context,source,category_id=7,page=2,detail='full')
        self.assertEqual(query.await_args.kwargs['page_size'],10)
        self.assertEqual(result['status'],'partial')
        self.assertEqual(len(result['citations']),1)
        self.assertIn('1 条内容暂无法核验',result['answer'])
        self.assertTrue(result['has_more'])

    async def test_fifty_long_entries_fit_request_storage_budget(self):
        docs={}
        for i in range(1,51):
            docs[i]=project_news(SimpleNamespace(id=i,title="'"*255,content="'"*600,
                category_id=7,publish_time=datetime(2024,1,1,tzinfo=timezone.utc),author=None))
        rows={'category_id':7,'name':'科技','total':50,'ids':list(docs)}
        source=SimpleNamespace(read_many=AsyncMock(return_value=docs))
        context=MagicMock(); context.__aenter__=AsyncMock(return_value=object()); context.__aexit__=AsyncMock(return_value=None)
        with patch('services.agent.catalog.get_category_catalog',new=AsyncMock(return_value=rows)):
            result=await build_catalog(lambda:context,source,category_id=7)
        self.assertEqual(len(result['citations']),50)
        self.assertLessEqual(len(result['answer'].encode('utf-8')),60000)

    async def test_missing_category_and_markdown_are_safe(self):
        source=SimpleNamespace(read_many=AsyncMock())
        context=MagicMock(); context.__aenter__=AsyncMock(return_value=object()); context.__aexit__=AsyncMock(return_value=None)
        with patch('services.agent.catalog.get_category_catalog',new=AsyncMock(return_value=None)):
            result=await build_catalog(lambda:context,source,category_name='不存在')
        self.assertEqual(result['status'],'clarification_required')
        source.read_many.assert_not_awaited()
