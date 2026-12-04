import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock
from services.rag.reference import ReferenceDraft, resolve_reference


class ReferenceTests(unittest.IsolatedAsyncioTestCase):
    async def test_explicit_quoted_article_is_resolved_without_model_guess(self):
        memory=SimpleNamespace(summary=None,messages=(
            {'role':'user','content':'关于“人工新闻标题”的报道主要说了什么？'},
            {'role':'assistant','content':'人工回答[E1]'},))
        manager=SimpleNamespace(structured=AsyncMock(side_effect=RuntimeError('must not call')))
        result=await resolve_reference('这篇报道有哪些具体细节？',memory,manager,model_id='test')
        self.assertEqual(result,{'status':'resolved','reference':'人工新闻标题'})
        result=await resolve_reference('这则新闻有哪些具体内容？',memory,manager,model_id='test')
        self.assertEqual(result,{'status':'resolved','reference':'人工新闻标题'})
        manager.structured.assert_not_awaited()

    async def test_explicit_article_rule_rejects_ambiguous_or_other_references(self):
        from services.rag.reference import explicit_article_reference
        def memory(text): return SimpleNamespace(summary=None,messages=({'role':'user','content':text},))
        for question,previous in [
            ('这篇报道说了什么？','关于“甲新闻”的报道与“乙新闻”的报道有什么不同？'),
            ('这篇报道有哪些细节？','关于“甲新闻”的报道与乙新闻的报道分别讲什么？'),
            ('关于乙事件，这篇报道说了什么？','关于“甲新闻”的报道主要说了什么？'),
            ('它有什么特点？','关于“人工新闻标题”的报道主要说了什么？'),
            ('这篇报道说了什么？','“人工新闻标题”和其他主题有什么关联？'),
            ('这篇报道说了什么？','关于“ 人工新闻标题 ”的报道是什么？'),
        ]:
            self.assertIsNone(explicit_article_reference(question,memory(previous)))

    async def test_failure_diagnostic_does_not_log_model_or_history(self):
        memory=SimpleNamespace(summary='PRIVATE-HISTORY',messages=())
        spec=SimpleNamespace(capabilities=SimpleNamespace(context_window=8192),max_output_tokens=256)
        manager=SimpleNamespace(settings=SimpleNamespace(select=lambda _:spec),
            structured=AsyncMock(side_effect=RuntimeError('PRIVATE-MODEL-ERROR')))
        with self.assertLogs('services.rag.reference',level='WARNING') as captured:
            result=await resolve_reference('它是什么？',memory,manager,model_id='test')
        self.assertEqual(result['status'],'clarification_required')
        self.assertNotIn('PRIVATE-',' '.join(captured.output))

    async def test_resolution_is_history_fragment_and_topic_switch_does_not_inherit(self):
        memory=SimpleNamespace(summary=None,messages=({'role':'user','content':'星海科技有什么新闻？'},))
        spec=SimpleNamespace(capabilities=SimpleNamespace(context_window=8192),max_output_tokens=256)
        manager=SimpleNamespace(settings=SimpleNamespace(select=lambda _:spec),
            structured=AsyncMock(return_value=SimpleNamespace(structured=ReferenceDraft(reference='星海科技'))))
        resolved=await resolve_reference('它发布了什么？',memory,manager,model_id='test')
        self.assertEqual(resolved,{'status':'resolved','reference':'星海科技'})
        unrelated=await resolve_reference('新能源电池有什么新闻？',memory,manager,model_id='test')
        self.assertEqual(unrelated['status'],'not_needed')
        self.assertEqual(manager.structured.await_count,1)
        manager.structured.return_value.structured=ReferenceDraft(reference='不存在的公司')
        self.assertEqual((await resolve_reference('它发布了什么？',memory,manager,model_id='test'))['status'],
                         'clarification_required')
        empty=SimpleNamespace(summary=None,messages=())
        self.assertEqual((await resolve_reference('它发布了什么？',empty,manager,model_id='test'))['status'],
                         'clarification_required')
