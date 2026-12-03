from datetime import datetime, timezone
from types import SimpleNamespace
import unittest
from services.rag.news_loader import clean_html, project_news, publication_time


class LoaderTests(unittest.TestCase):
    def test_html_offsets_and_facts(self):
        raw = "<p>中国企业 A-12 于2024年1月增长10%&amp;20%。</p>\n<script>坏内容</script><p>第二段</p>"
        clean = clean_html(raw)
        self.assertEqual(clean.text, "中国企业 A-12 于2024年1月增长10%&20%。 第二段")
        self.assertEqual(len(clean.text), len(clean.spans))
        for char, (start, end) in zip(clean.text, clean.spans):
            self.assertTrue(0 <= start < end <= len(raw))
            if char == "&":
                self.assertEqual(raw[start:end], "&amp;")

    def test_html_cell_boundaries_preserve_numeric_facts(self):
        self.assertEqual(clean_html("<table><tr><td>12</td><td>34</td></tr></table>").text, "12 34")
        self.assertEqual(clean_html("<h3>2024</h3><h3>2025</h3>").text, "2024 2025")
        raw = "12<b>34</b>"
        cleaned = clean_html(raw)
        self.assertEqual(cleaned.text, "1234")
        for char, (start, end) in zip(cleaned.text, cleaned.spans):
            self.assertEqual(raw[start:end], char)

    def test_time_modes_and_no_double_conversion(self):
        wall = datetime(2024, 1, 1, 8)
        self.assertEqual(publication_time(wall).hour, 8)
        actual = publication_time(wall, "legacy_source_wall")
        self.assertEqual(actual, datetime(2024, 1, 1, tzinfo=timezone.utc))
        self.assertEqual(publication_time(actual, "legacy_source_wall"), actual)
        self.assertIsNone(publication_time(None))
        with self.assertRaises(ValueError):
            publication_time(None, "typo")

    def test_empty_missing_and_revision(self):
        row = SimpleNamespace(id=1, title="标题", content="<p> </p>", category_id=1,
                              publish_time=None, author=None)
        self.assertIsNone(project_news(row))
        row.content = "日期2024-01-01"
        first = project_news(row)
        self.assertIsNone(first.publish_time)
        self.assertIsNone(first.author)
        self.assertEqual(first.revision, project_news(row).revision)
        row.content += "修改"
        self.assertNotEqual(first.revision, project_news(row).revision)

    def test_duplicate_content_preserves_distinct_source_and_time(self):
        first = SimpleNamespace(id=1, title="标题", content="相同正文", category_id=1,
                                publish_time=datetime(2024, 1, 1), author="甲")
        second = SimpleNamespace(id=2, title="标题", content="相同正文", category_id=1,
                                 publish_time=datetime(2024, 1, 2), author="乙")
        a, b = project_news(first), project_news(second)
        self.assertEqual(a.clean.text, b.clean.text)
        self.assertNotEqual(a.author, b.author)
        self.assertNotEqual(a.publish_time, b.publish_time)
        self.assertNotEqual(a.revision, b.revision)

    def test_unicode_entities_and_invalid(self):
        self.assertEqual(clean_html("&#x1F30F; &nbsp; &#65;").text, "🌏 A")
        with self.assertRaises(ValueError):
            clean_html(None)
        with self.assertRaises(ValueError):
            publication_time("2024-01-01")
