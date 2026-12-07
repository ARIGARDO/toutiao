"""新闻详情原地解读：仅依据指定新闻原文生成摘要与关键要点，不做检索或 Agent。"""
from contextlib import aclosing
from datetime import datetime, timezone

SYSTEM = ('你是新闻编辑助手。只依据用户提供的这一篇新闻原文，输出简洁的中文解读：'
          '先用 2–3 句话给出核心摘要，然后列出 3–5 条关键要点（按原文实际信息决定数量，'
          '不要凑数）。不要引用其他新闻，不要编造原文没有的数据，不要输出标题以外的链接。'
          '使用 Markdown：摘要为段落，「关键要点」为有序列表。')
MAX_CHARS = 6000


def build_prompt(document):
    if document is None:
        raise LookupError('news not found')
    text = document.clean.text[:MAX_CHARS]
    published = document.publish_time.isoformat() if document.publish_time else '未知'
    return [
        {'role': 'system', 'content': SYSTEM},
        {'role': 'user', 'content': f'标题：{document.title}\n发布时间：{published}\n原文：\n{text}'},
    ]


async def stream_interpret(*, manager, source, news_id, model_id='agnes-flash'):
    if type(news_id) is not int or news_id <= 0:
        raise ValueError('invalid news id')
    document = await source.read(news_id)
    if document is None:
        raise LookupError('news not found')
    prompt = build_prompt(document)
    async with aclosing(manager.stream(prompt, model_id=model_id)) as stream:
        async for chunk in stream:
            if chunk.text:
                yield chunk.text
