"""Explicitly create only additive S04 conversation tables; never migrate business tables."""
import asyncio
import sys
from pathlib import Path
from sqlalchemy import inspect
from sqlalchemy.exc import OperationalError
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from config.db_conf import async_engine
from models.conversation import Conversation, ChatMessage, AnswerVersion, ConversationSummary, CitationSnapshot
from models.users import Base
from models.chat_request import ChatRequestState

TABLES = [Conversation.__table__, ChatMessage.__table__, AnswerVersion.__table__,
          ConversationSummary.__table__, CitationSnapshot.__table__, ChatRequestState.__table__]


async def ensure_schema(connection):
    await connection.run_sync(lambda sync: Base.metadata.create_all(sync, tables=TABLES))
    for table,column in (('ai_citation_snapshot','source_spans'),('ai_message','request_scope')):
        columns=await connection.run_sync(lambda sync: {item['name'] for item in
            inspect(sync).get_columns(table)})
        if column not in columns:
            try:
                await connection.exec_driver_sql(f'ALTER TABLE {table} ADD COLUMN {column} JSON NULL')
            except OperationalError as error:
                # Concurrent additive initializers may have added the same column.
                if not error.orig.args or error.orig.args[0] != 1060:
                    raise
    request_columns=await connection.run_sync(lambda sync: {item['name'] for item in
        inspect(sync).get_columns('ai_chat_request')})
    for column,size in (('answer_version_id',32),('result_code',40)):
        if column not in request_columns:
            try:
                await connection.exec_driver_sql(f'ALTER TABLE ai_chat_request ADD COLUMN {column} VARCHAR({size}) NULL')
            except OperationalError as error:
                if not error.orig.args or error.orig.args[0] != 1060: raise


async def main():
    try:
        async with async_engine.begin() as connection:
            await ensure_schema(connection)
    finally:
        await async_engine.dispose()


if __name__ == '__main__':
    asyncio.run(main())
