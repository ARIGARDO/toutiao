"""Short-transaction, owner-scoped conversation mutations and reads."""
from sqlalchemy import select, update
from models.conversation import Conversation, ChatMessage, AnswerVersion, ConversationSummary


def _id(value):
    if type(value) is not int or value <= 0:
        raise ValueError('authenticated user id required')
    return value


def _text(value, maximum):
    if (not isinstance(value, str) or not value.strip() or len(value) > maximum
            or (maximum == 60000 and len(value.encode('utf-8')) > 60000)):
        raise ValueError('invalid text')
    return value


class ConversationStore:
    def __init__(self, sessions):
        self.sessions = sessions

    async def _owned(self, session, user_id, conversation_id, *, lock=False):
        _id(user_id)
        if not isinstance(conversation_id, str) or len(conversation_id) != 32:
            raise ValueError('invalid conversation id')
        query = select(Conversation).where(Conversation.id == conversation_id, Conversation.user_id == user_id)
        if lock:
            query = query.with_for_update()
        row = (await session.execute(query)).scalar_one_or_none()
        if row is None:
            raise LookupError('conversation not found')
        return row

    async def create(self, user_id, title, model_id):
        _id(user_id)
        _text(title, 200); _text(model_id, 80)
        async with self.sessions.begin() as session:
            row = Conversation(user_id=user_id, title=title, model_id=model_id)
            session.add(row)
            await session.flush()
            return row.id

    async def append(self, user_id, conversation_id, role, content):
        if role not in {'user', 'assistant'}:
            raise ValueError('invalid role')
        _text(content, 60000)
        async with self.sessions.begin() as session:
            conversation = await self._owned(session, user_id, conversation_id, lock=True)
            row = ChatMessage(conversation_id=conversation.id, sequence=conversation.next_sequence,
                              role=role, content=content)
            conversation.next_sequence += 1
            conversation.revision += 1
            session.add(row)
            await session.flush()
            if role == 'assistant':
                session.add(AnswerVersion(message_id=row.id, version=1, content=content,
                                          status='completed', model_id=conversation.model_id))
            return row.id

    async def history(self, user_id, conversation_id):
        async with self.sessions() as session:
            conversation = await self._owned(session, user_id, conversation_id)
            rows = (await session.execute(select(ChatMessage).where(
                ChatMessage.conversation_id == conversation.id).order_by(ChatMessage.sequence))).scalars().all()
            latest = {}
            answer_ids = [r.id for r in rows if r.role == 'assistant']
            if answer_ids:
                versions = (await session.execute(select(AnswerVersion).where(
                    AnswerVersion.message_id.in_(answer_ids), AnswerVersion.status == 'completed')
                    .order_by(AnswerVersion.version))).scalars().all()
                latest = {v.message_id: v.content for v in versions}
            return [(r.id, r.sequence, r.role, latest.get(r.id, r.content)) for r in rows]

    async def state(self, user_id, conversation_id):
        async with self.sessions() as session:
            row = await self._owned(session, user_id, conversation_id)
            return {'revision': row.revision, 'model_id': row.model_id}

    async def regenerate(self, user_id, conversation_id, message_id, content, *, expected_revision, expected_model):
        _text(content, 60000)
        if type(expected_revision) is not int or expected_revision < 0:
            raise ValueError('invalid expected revision')
        _text(expected_model, 80)
        async with self.sessions.begin() as session:
            conversation = await self._owned(session, user_id, conversation_id, lock=True)
            if conversation.revision != expected_revision or conversation.model_id != expected_model:
                raise RuntimeError('conversation changed during generation')
            latest = (await session.execute(select(ChatMessage).where(
                ChatMessage.conversation_id == conversation.id).order_by(
                ChatMessage.sequence.desc()).limit(1))).scalar_one_or_none()
            if latest is None or latest.id != message_id or latest.role != 'assistant':
                raise ValueError('only the latest assistant message can be regenerated')
            previous = (await session.execute(select(AnswerVersion.version).where(
                AnswerVersion.message_id == latest.id).order_by(AnswerVersion.version.desc())
                .limit(1))).scalar_one()
            version = AnswerVersion(message_id=latest.id, version=previous + 1, content=content,
                                    status='completed', model_id=conversation.model_id)
            session.add(version)
            conversation.revision += 1
            await session.execute(update(ConversationSummary).where(
                ConversationSummary.conversation_id == conversation.id).values(valid=False))
            await session.flush()
            return version.id

    async def change_model(self, user_id, conversation_id, model_id):
        _text(model_id, 80)
        async with self.sessions.begin() as session:
            row = await self._owned(session, user_id, conversation_id, lock=True)
            if row.model_id != model_id:
                row.model_id = model_id
                row.revision += 1
                await session.execute(update(ConversationSummary).where(
                    ConversationSummary.conversation_id == row.id).values(valid=False))

    async def remove(self, user_id, conversation_id):
        async with self.sessions.begin() as session:
            row = await self._owned(session, user_id, conversation_id, lock=True)
            await session.delete(row)
