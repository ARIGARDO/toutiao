"""S06 独立后端入口：运行一次单 Agent / 路由任务并输出轨迹（不接正式 UI）。

用法示例：
  python scripts/run_agent.py --question "对比大石峡与引汉济渭两个工程的关键数据" \
      --username agent-smoke --database news_app --index-config /path/index.json \
      --reranker-path /path/bge-reranker-base
"""
import argparse
import asyncio
import json
import sys
from pathlib import Path
from uuid import uuid4

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from sqlalchemy import select
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from config.db_conf import async_engine
from config.index_conf import IndexSettings
from config.llm_conf import load_model_settings
from crud import users as user_crud
from models.users import User
from services.agent.service import AgentService
from services.conversations.store import ConversationStore
from services.indexing.source import NewsSource
from services.llm import ModelManager
from services.rag.search import open_search


def parse_args():
    parser = argparse.ArgumentParser(description='Run one S06 agent task')
    parser.add_argument('--question', required=True)
    parser.add_argument('--username', default='agent-user')
    parser.add_argument('--database', default=None)
    parser.add_argument('--index-config', required=True)
    parser.add_argument('--reranker-path', help='Deprecated: use reranker_path in index JSON')
    parser.add_argument('--model', required=True)
    parser.add_argument('--mode', default='auto', choices=['auto', 'manual'])
    parser.add_argument('--news-id', type=int)
    parser.add_argument('--category-id', type=int)
    parser.add_argument('--conversation-id')
    parser.add_argument('--max-decisions', type=int, default=6)
    return parser.parse_args()


async def main():
    args = parse_args()
    import os
    url = async_engine.url.set(database=args.database) if args.database else async_engine.url
    engine = create_async_engine(url)
    sessions = async_sessionmaker(engine, expire_on_commit=False)
    settings = load_model_settings()
    manager = ModelManager(settings)
    config = IndexSettings.model_validate_json(Path(args.index_config).read_text(encoding='utf-8'))
    async with open_search(config, sessions, args.reranker_path, manager=manager) as search:
        source = NewsSource(sessions, legacy_manifest=json.loads(config.legacy_manifest.read_text())
                            if config.legacy_manifest else None)
        service = AgentService(sessions, manager, search, source, model_id=args.model)
        async with sessions.begin() as session:
            user = (await session.execute(select(User).where(User.username == args.username))).scalar_one_or_none()
            if user is None:
                user = User(username=args.username, password='x', phone='0')
                session.add(user)
                await session.flush()
            user_id, token = user.id, await user_crud.create_token(session, user.id)
        conversation = args.conversation_id or await ConversationStore(sessions).create(
            user_id, 'agent-cli', args.model)
        result = await service.answer(token, conversation, {
            'question': args.question, 'mode': args.mode,
            'news_id': args.news_id, 'category_id': args.category_id})
        output = {'conversation_id': conversation, 'status': result.get('status'),
                  'route': result.get('route'), 'route_reason': result.get('route_reason'),
                  'answer': result.get('answer'),
                  'citations': [{'label': getattr(c, 'label', None), 'news_id': getattr(c, 'news_id', None),
                                 'title': getattr(c, 'title', None), 'detail_path': getattr(c, 'detail_path', None)}
                                for c in (result.get('citations') or [])],
                  'tool_trace': result.get('tool_trace'), 'budget': result.get('budget'),
                  'statistics': result.get('statistics'), 'error': result.get('error')}
        print(json.dumps(output, ensure_ascii=False, indent=2))
    await engine.dispose()


if __name__ == '__main__':
    asyncio.run(main())
