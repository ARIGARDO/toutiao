"""A scoped, paginated catalogue backed by current database documents."""
import re
from crud.news import get_category_catalog
from services.rag.evidence import Evidence
from services.rag.generation import plain_output


def _markdown_text(value):
    return re.sub(r'([\\`*_{}\[\]<>#])', r'\\\1', value)


def _excerpt(text, limit, detail):
    if detail == 'brief':
        match = re.search(r'[。！？!?]', text[:limit])
        if match: return text[:match.end()]
    if len(text) > limit:
        return text[:limit] + '…'
    return text


async def build_catalog(sessions, source, *, category_id=None, category_name=None, page=1, detail='brief'):
    if detail not in {'brief','full'}:
        raise ValueError('invalid detail')
    page_size = 10 if detail == 'full' else 50
    async with sessions() as session:
        result = await get_category_catalog(session, category_id=category_id, category_name=category_name,
                                            page=page, page_size=page_size)
    if result is None:
        return {'status':'clarification_required','answer':'没有找到对应的新闻分类，请指定已有分类。','citations':[]}
    docs = await source.read_many(result['ids'])
    # Re-read before returning; source revisions fence against changes during construction.
    current = await source.read_many(result['ids'])
    lines=[]; citations=[]
    for doc_id in result['ids']:
        doc=docs.get(doc_id); fresh=current.get(doc_id)
        if (doc is None or fresh is None or doc.revision != fresh.revision
                or doc.category_id != result['category_id'] or fresh.category_id != result['category_id']):
            continue
        excerpt=_excerpt(doc.clean.text, 800 if detail == 'full' else 110, detail)
        end=min(len(doc.clean.text), len(excerpt)-1 if len(doc.clean.text) > (800 if detail == 'full' else 110) and excerpt.endswith('…') else len(excerpt))
        if end <= 0: continue
        label=f'E{len(citations)+1}'
        citations.append(Evidence(label, doc.news_id, doc.title,
            doc.publish_time.isoformat() if doc.publish_time else None,
            doc.clean.text[:end], 0, end, doc.clean.spans[:end], doc.revision, (), f'/news/detail/{doc.news_id}'))
        number=(page-1)*page_size+len(citations)
        title = doc.title[:64] + ('…' if len(doc.title) > 64 else '')
        lines.append(f'{number}. **{_markdown_text(title)}**：{_markdown_text(excerpt)} [{label}]')
    first=(page-1)*page_size
    covered=min(first+len(result['ids']),result['total'])
    heading=f"### { _markdown_text(result['name']) }新闻\n\n共 {result['total']} 条，本页列出第 {first+1 if result['ids'] else 0}—{covered} 条。"
    if detail == 'full': heading += ' 每条展示原文摘录（最多 800 字），完整内容可查看来源。'
    if len(citations) < len(result['ids']): heading += f" 有 {len(result['ids'])-len(citations)} 条内容暂无法核验，未列出。"
    if covered < result['total']: heading += f' 还有 {result["total"]-covered} 条，可继续查看下一页。'
    answer=heading+('\n\n'+'\n\n'.join(lines) if lines else '\n\n这一页暂无可展示的新闻。')
    return {'status':'partial' if len(citations)<len(result['ids']) or covered<result['total'] else 'complete',
            'answer':plain_output(answer),'citations':citations,'total':result['total'],
            'page':page,'page_size':page_size,'category_name':result['name'],
            'has_more':covered<result['total']}
