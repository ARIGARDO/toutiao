"""Explicitly create only additive S04 conversation tables; never migrate business tables."""
import asyncio
import sys
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from config.db_conf import async_engine
from models.conversation import Conversation, ChatMessage, AnswerVersion, ConversationSummary, CitationSnapshot
from models.users import Base

TABLES = [Conversation.__table__, ChatMessage.__table__, AnswerVersion.__table__,
          ConversationSummary.__table__, CitationSnapshot.__table__]


async def main():
    try:
        async with async_engine.begin() as connection:
            await connection.run_sync(lambda sync: Base.metadata.create_all(sync, tables=TABLES))
    finally:
        await async_engine.dispose()


if __name__ == '__main__':
    asyncio.run(main())
