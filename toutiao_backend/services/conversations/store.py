"""Short-transaction, owner-scoped conversation mutations and reads."""
import re
from sqlalchemy import select, update
from datetime import datetime, timezone
from models.conversation import Conversation, ChatMessage, AnswerVersion, ConversationSummary, CitationSnapshot


def _id(value):
    if type(value) is not int or value <= 0:
        raise ValueError('authenticated user id required')
    return value


def _derive_title(text):
    cleaned=' '.join(str(text).split())
    return cleaned[:30] if cleaned else '新会话'


def _text(value, maximum):
    if (not isinstance(value, str) or not value.strip() or len(value) > maximum
            or (maximum == 60000 and len(value.encode('utf-8')) > 60000)):
        raise ValueError('invalid text')
    return value


class ConversationStore:
    def __init__(self, sessions):
        self.sessions = sessions

    @staticmethod
    async def _complete_request(session,user_id,conversation_id,request_id,version_id):
        if request_id is None:
            return
        from services.chat.guard import check_request
        check_request(request_id)
        from models.chat_request import ChatRequestState
        row=(await session.execute(select(ChatRequestState).where(
            ChatRequestState.id==request_id,ChatRequestState.user_id==user_id,
            ChatRequestState.conversation_id==conversation_id).with_for_update())).scalar_one_or_none()
        if row is None or row.status!='generating':
            raise RuntimeError('request is not generating')
        check_request(request_id)
        row.status='completed'
        row.answer_version_id=version_id
        row.partial_text=None
        from services.chat.guard import begin_commit
        begin_commit(request_id)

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

    async def history(self, user_id, conversation_id, *, detailed=False):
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
                latest = {v.message_id: v for v in versions}
            if not detailed:
                return [(r.id, r.sequence, r.role, latest[r.id].content if r.id in latest else r.content) for r in rows]
            citations={}
            version_ids=[version.id for version in latest.values()]
            if version_ids:
                snapshots=(await session.execute(select(CitationSnapshot).where(
                    CitationSnapshot.answer_version_id.in_(version_ids)).order_by(CitationSnapshot.label))).scalars().all()
                for item in snapshots:
                    citations.setdefault(item.answer_version_id,[]).append({
                        'label':item.label,'news_id':item.news_id,'title':item.title,
                        'publish_time':item.publish_time.isoformat()+'Z' if item.publish_time else None,
                        'text':item.text,'start':item.start,'end':item.end,
                        'source_status':'unknown','snapshot':True})
                # Labels are numeric identifiers: E2 must precede E10 in long catalogues.
                for items in citations.values():
                    items.sort(key=lambda item: (0, int(item['label'][1:]))
                               if re.fullmatch(r'E[1-9]\d*', item['label']) else (1, item['label']))
            return [{'id':r.id,'sequence':r.sequence,'role':r.role,
                     'content':latest[r.id].content if r.id in latest else r.content,
                     'answer_version_id':latest[r.id].id if r.id in latest else None,
                     'trace': (r.request_scope or {}).get('trace') if isinstance(r.request_scope, dict) else None,
                     'citations':citations.get(latest[r.id].id,[]) if r.id in latest else []} for r in rows]

    async def state(self, user_id, conversation_id):
        async with self.sessions() as session:
            row = await self._owned(session, user_id, conversation_id)
            return {'revision': row.revision, 'model_id': row.model_id}

    async def begin_turn(self, user_id, conversation_id, content, settings, *, request_scope):
        _text(content,60000)
        async with self.sessions.begin() as session:
            conversation=await self._owned(session,user_id,conversation_id,lock=True)
            settings.select(conversation.model_id)
            if conversation.next_sequence == 0 and (conversation.title or '').strip() in {'', '新会话'}:
                conversation.title = _derive_title(content)
            row=ChatMessage(conversation_id=conversation.id,sequence=conversation.next_sequence,
                            role='user',content=content,request_scope=request_scope)
            session.add(row)
            conversation.next_sequence+=1
            conversation.revision+=1
            await session.flush()
            return {'message_id':row.id,'revision':conversation.revision,'model_id':conversation.model_id}

    async def backfill_default_titles(self,user_id):
        _id(user_id)
        async with self.sessions.begin() as session:
            rows=(await session.execute(select(Conversation).where(
                Conversation.user_id==user_id,Conversation.title=='新会话'))).scalars().all()
            for conversation in rows:
                message=(await session.execute(select(ChatMessage).where(
                    ChatMessage.conversation_id==conversation.id,ChatMessage.role=='user')
                    .order_by(ChatMessage.sequence).limit(1))).scalar_one_or_none()
                if message is not None:
                    conversation.title=_derive_title(message.content)

    async def regeneration_state(self,user_id,conversation_id):
        async with self.sessions() as session:
            conversation=await self._owned(session,user_id,conversation_id)
            messages=(await session.execute(select(ChatMessage).where(
                ChatMessage.conversation_id==conversation.id).order_by(ChatMessage.sequence.desc()).limit(2))).scalars().all()
            if (len(messages)!=2 or messages[0].role!='assistant' or messages[1].role!='user'
                    or not isinstance(messages[1].request_scope,dict)):
                raise ValueError('latest answer or its original scope is unavailable')
            return {'message_id':messages[0].id,'question':messages[1].content,
                    'question_sequence':messages[1].sequence,'answer_sequence':messages[0].sequence,
                    'request_scope':messages[1].request_scope,'revision':conversation.revision,
                    'model_id':conversation.model_id}

    async def record_resolution(self,user_id,conversation_id,turn,resolution):
        async with self.sessions.begin() as session:
            conversation=await self._owned(session,user_id,conversation_id,lock=True)
            if conversation.revision!=turn['revision'] or conversation.model_id!=turn['model_id']:
                raise RuntimeError('conversation changed during retrieval')
            message=await session.get(ChatMessage,turn['message_id'])
            if message is None or message.conversation_id!=conversation.id or message.role!='user':
                raise RuntimeError('conversation turn changed')
            scope=dict(message.request_scope or {})
            scope['_resolved']=resolution
            message.request_scope=scope

    async def commit_answer(self,user_id,conversation_id,turn,answer,citations,*,request_id=None,trace=None,task_state=None):
        _text(answer,60000)
        if not isinstance(citations,(list,tuple)):
            raise ValueError('invalid citations')
        async with self.sessions.begin() as session:
            conversation=await self._owned(session,user_id,conversation_id,lock=True)
            if conversation.revision!=turn['revision'] or conversation.model_id!=turn['model_id']:
                raise RuntimeError('conversation changed during generation')
            latest=(await session.execute(select(ChatMessage).where(
                ChatMessage.conversation_id==conversation.id).order_by(ChatMessage.sequence.desc())
                .limit(1))).scalar_one_or_none()
            if latest is None or latest.id!=turn['message_id'] or latest.role!='user':
                raise RuntimeError('conversation turn changed')
            scope = {}
            if trace: scope['trace'] = trace
            if task_state is not None: scope['pending_task'] = task_state
            row=ChatMessage(conversation_id=conversation.id,sequence=conversation.next_sequence,
                            role='assistant',content=answer, request_scope=scope or None)
            session.add(row); conversation.next_sequence+=1; conversation.revision+=1
            await session.flush()
            version=AnswerVersion(message_id=row.id,version=1,content=answer,status='completed',
                                  model_id=conversation.model_id)
            session.add(version); await session.flush()
            for item in citations:
                date=datetime.fromisoformat(item.publish_time) if item.publish_time else None
                if date is not None and date.utcoffset() is not None:
                    date=date.astimezone(timezone.utc).replace(tzinfo=None)
                session.add(CitationSnapshot(answer_version_id=version.id,label=item.label,
                    news_id=item.news_id,title=item.title,publish_time=date,source_revision=item.source_revision,
                    start=item.start,end=item.end,source_spans=item.source_spans,text=item.text,source_url=None))
            await self._complete_request(session,user_id,conversation.id,request_id,version.id)
            return {'message_id':row.id,'answer_version_id':version.id}

    async def regenerate(self, user_id, conversation_id, message_id, content, *, expected_revision, expected_model, citations=(), request_id=None, trace=None):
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
            if trace:
                latest.request_scope = {'trace': trace}
            version = AnswerVersion(message_id=latest.id, version=previous + 1, content=content,
                                    status='completed', model_id=conversation.model_id)
            session.add(version)
            conversation.revision += 1
            await session.execute(update(ConversationSummary).where(
                ConversationSummary.conversation_id == conversation.id).values(valid=False))
            await session.flush()
            for item in citations:
                date=datetime.fromisoformat(item.publish_time) if item.publish_time else None
                if date is not None and date.utcoffset() is not None:
                    date=date.astimezone(timezone.utc).replace(tzinfo=None)
                session.add(CitationSnapshot(answer_version_id=version.id,label=item.label,
                    news_id=item.news_id,title=item.title,publish_time=date,source_revision=item.source_revision,
                    start=item.start,end=item.end,source_spans=item.source_spans,text=item.text,source_url=None))
            await self._complete_request(session,user_id,conversation.id,request_id,version.id)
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

    async def rename(self,user_id,conversation_id,title):
        _text(title,200)
        async with self.sessions.begin() as session:
            row=await self._owned(session,user_id,conversation_id,lock=True)
            if row.title!=title:
                row.title=title
                row.revision+=1

    async def citation_history(self,user_id,conversation_id,answer_version_id,source):
        async with self.sessions() as session:
            conversation=await self._owned(session,user_id,conversation_id)
            version=(await session.execute(select(AnswerVersion).join(ChatMessage,
                AnswerVersion.message_id==ChatMessage.id).where(
                AnswerVersion.id==answer_version_id,ChatMessage.conversation_id==conversation.id))).scalar_one_or_none()
            if version is None:
                raise LookupError('answer not found')
            rows=(await session.execute(select(CitationSnapshot).where(
                CitationSnapshot.answer_version_id==version.id).order_by(CitationSnapshot.label))).scalars().all()
        try:
            documents=await source.read_many(sorted({row.news_id for row in rows}))
        except Exception:
            documents=None
        result=[]
        for row in rows:
            document=documents.get(row.news_id) if documents is not None else None
            status=('unknown' if documents is None else 'missing' if row.news_id not in documents else
                    'changed' if document is None else
                    'current' if document.revision==row.source_revision else 'changed')
            result.append({'label':row.label,'news_id':row.news_id,'title':row.title,
                           'publish_time':row.publish_time.isoformat()+'Z' if row.publish_time else None,
                           'text':row.text,'start':row.start,'end':row.end,'source_spans':row.source_spans,
                           'source_revision':row.source_revision,'source_url':row.source_url,
                           'source_status':status,'position_status':'known' if row.source_spans is not None else 'unknown'})
        return result

    async def active_requests(self, user_id):
        from models.chat_request import ChatRequestState
        async with self.sessions() as session:
            rows=(await session.execute(select(ChatRequestState.id).where(
                ChatRequestState.user_id==_id(user_id),
                ChatRequestState.status.in_(['pending','generating'])))).scalars().all()
            return len(rows)

    async def clear_all(self, user_id):
        _id(user_id)
        async with self.sessions.begin() as session:
            rows=(await session.execute(select(Conversation).where(
                Conversation.user_id==user_id).with_for_update())).scalars().all()
            for row in rows:
                await session.delete(row)
            return len(rows)

    async def remove(self, user_id, conversation_id):
        async with self.sessions.begin() as session:
            row = await self._owned(session, user_id, conversation_id, lock=True)
            await session.delete(row)
