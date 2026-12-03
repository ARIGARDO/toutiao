from pathlib import Path
from types import SimpleNamespace
import unittest
from transformers import AutoTokenizer
from services.rag.news_loader import project_news
from services.rag.chunking import Chunker

MODEL = Path(__file__).resolve().parents[2] / ".runtime/s01-models/bge-large-zh-v1.5"


class ChunkTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tokenizer = AutoTokenizer.from_pretrained(MODEL, local_files_only=True)

    def document(self, text, title="人工新闻"):
        return project_news(SimpleNamespace(id=1, title=title, content=text,
                            publish_time=None, author=None, category_id=1))

    def test_reproducible_positions_and_budget(self):
        document = self.document("<p>2024年12月31日，甲公司发布A-123型号，增长35%。</p>" * 90)
        splitter = Chunker(self.tokenizer)
        chunks = splitter.split(document)
        self.assertEqual(chunks, splitter.split(document))
        self.assertGreater(len(chunks), 1)
        covered = set()
        for chunk in chunks:
            self.assertEqual(document.clean.text[chunk.start:chunk.end], chunk.text)
            self.assertEqual(document.clean.spans[chunk.start:chunk.end], chunk.source_spans)
            self.assertLessEqual(splitter.count(chunk.text), 256)
            self.assertLessEqual(splitter.count(chunk.encoded_text, special=True), 512)
            covered.update(range(chunk.start, chunk.end))
        self.assertEqual(covered, set(range(len(document.clean.text))))
        for first, second in zip(chunks, chunks[1:]):
            self.assertLess(first.start, second.start)
            self.assertLessEqual(splitter.count(document.clean.text[second.start:first.end]), 48)

    def test_paragraph_boundary_precedes_later_sentence(self):
        document = self.document("<p>" + "甲" * 160 + "</p><p>" + "乙" * 60 + "。" + "丙" * 100 + "</p>")
        chunks = Chunker(self.tokenizer).split(document)
        self.assertEqual(chunks[0].end, 161)
        self.assertIn(161, document.clean.paragraph_breaks)

    def test_empty_title_budget_and_parameters(self):
        splitter = Chunker(self.tokenizer)
        self.assertEqual(len(splitter.split(self.document("短新闻"))), 1)
        with self.assertRaises(ValueError):
            splitter.split(self.document("内容", title="标题" * 600))
        for target, overlap in [(0, 0), (256, -1), (256, 256), (True, 0)]:
            with self.assertRaises(ValueError):
                Chunker(self.tokenizer, target, overlap)
