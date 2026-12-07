"""新闻详情原地解读：提示词绑定新闻、流式输出与不存在处理。"""
import unittest
from types import SimpleNamespace

from services.news_interpret import build_prompt, stream_interpret


class FakeSource:
    def __init__(self, doc):
        self.doc = doc

    async def read(self, news_id):
        return self.doc if self.doc and self.doc.news_id == news_id else None


class FakeManager:
    def __init__(self, chunks):
        self.chunks = chunks

    def stream(self, prompt, *, model_id=None):
        self.prompt = prompt
        async def gen():
            for text in self.chunks:
                yield SimpleNamespace(text=text)
        return gen()


class NewsInterpretTests(unittest.IsolatedAsyncioTestCase):
    def test_prompt_binds_only_current_news(self):
        doc = SimpleNamespace(news_id=102, title='标题', publish_time=None,
                              clean=SimpleNamespace(text='原文内容'))
        prompt = build_prompt(doc)
        self.assertIn('标题', prompt[1]['content'])
        self.assertIn('原文内容', prompt[1]['content'])
        self.assertIn('不要引用其他新闻', prompt[0]['content'])

    async def test_stream_yields_chunks(self):
        doc = SimpleNamespace(news_id=102, title='标题', publish_time=None,
                              clean=SimpleNamespace(text='原文内容'))
        manager = FakeManager(['摘要', '要点'])
        texts = [text async for text in stream_interpret(manager=manager, source=FakeSource(doc), news_id=102)]
        self.assertEqual(''.join(texts), '摘要要点')

    async def test_missing_news_raises(self):
        with self.assertRaises(LookupError):
            _ = [text async for text in stream_interpret(manager=FakeManager([]), source=FakeSource(None), news_id=999)]
