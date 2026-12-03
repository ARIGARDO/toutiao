import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock
from services.rag.query_analysis import Rewrite, analyze_query


class QueryAnalysisTests(unittest.IsolatedAsyncioTestCase):
    async def test_additive_rewrite_and_constraint_preservation(self):
        original = '2023年星海公司 A123 新闻'
        manager = SimpleNamespace(structured=AsyncMock(return_value=SimpleNamespace(
            structured=Rewrite(query=original + ' 芯片 发布'))))
        result = await analyze_query(original, manager=manager, rewrite=True)
        self.assertEqual(result.rewrite_status, 'rewritten')
        self.assertIn(original, result.query)
        manager.structured.return_value.structured = Rewrite(query='星海公司 芯片')
        result = await analyze_query(original, manager=manager, rewrite=True)
        self.assertEqual((result.query, result.rewrite_status), (original, 'rejected_constraints'))
        for extra in (' 2024年', ' B123', ' 排除星海'):
            manager.structured.return_value.structured = Rewrite(query=original + extra)
            result = await analyze_query(original, manager=manager, rewrite=True)
            self.assertEqual((result.query, result.rewrite_status), (original, 'rejected_constraints'))

    async def test_disabled_unavailable_invalid_and_failure(self):
        self.assertEqual((await analyze_query(' 查询 ')).query, '查询')
        self.assertEqual((await analyze_query('查询', rewrite=True)).rewrite_status, 'unavailable')
        manager = SimpleNamespace(structured=AsyncMock(side_effect=RuntimeError('unavailable')))
        self.assertEqual((await analyze_query('查询', manager=manager, rewrite=True)).rewrite_status, 'failed')
        manager.structured = AsyncMock(return_value=SimpleNamespace(structured={'query': ' '}))
        self.assertEqual((await analyze_query('查询', manager=manager, rewrite=True)).rewrite_status, 'rejected_constraints')
        manager.structured = AsyncMock(return_value=SimpleNamespace(structured={'query': None}))
        self.assertEqual((await analyze_query('查询', manager=manager, rewrite=True)).rewrite_status, 'failed')
        for query in (None, '', ' ', 'x' * 4097):
            with self.assertRaises(ValueError):
                await analyze_query(query)
        with self.assertRaises(ValueError):
            await analyze_query('query', rewrite=1)
