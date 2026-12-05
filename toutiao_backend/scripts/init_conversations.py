"""Explicitly create only additive S04 conversation tables; never migrate business tables."""
import asyncio
import copy
import sys
from pathlib import Path
from sqlalchemy import inspect, Integer, MetaData
from sqlalchemy.exc import OperationalError
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from config.db_conf import async_engine
from models.conversation import Conversation, ChatMessage, AnswerVersion, ConversationSummary, CitationSnapshot
from models.users import Base, User
from models.chat_request import ChatRequestState

TABLES = [Conversation.__table__, ChatMessage.__table__, AnswerVersion.__table__,
          ConversationSummary.__table__, CitationSnapshot.__table__, ChatRequestState.__table__]


async def ensure_schema(connection):
    def create_tables(sync):
        # Existing installations can use INT UNSIGNED for user.id.  MySQL
        # requires referencing integer columns to have the same signedness.
        columns=inspect(sync).get_columns('user')
        identity=next((item['type'] for item in columns if item['name']=='id'),None)
        if not isinstance(identity,Integer):
            raise ValueError('existing user.id must be an integer type')
        metadata=MetaData()
        User.__table__.to_metadata(metadata)
        copies=[table.to_metadata(metadata) for table in TABLES]
        metadata.tables['user'].c.id.type=copy.copy(identity)
        for name in ('ai_conversation','ai_chat_request'):
            metadata.tables[name].c.user_id.type=copy.copy(identity)
        metadata.create_all(sync,tables=copies)
    await connection.run_sync(create_tables)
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
    if 'partial_text' not in request_columns:
        try:
            await connection.exec_driver_sql('ALTER TABLE ai_chat_request ADD COLUMN partial_text TEXT NULL')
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
