"""Transactional outbox, lease fencing and bounded retry bookkeeping."""
from datetime import datetime, timedelta, timezone
from contextlib import asynccontextmanager
from sqlalchemy import text
from uuid import uuid4
from hashlib import sha256
from sqlalchemy import select, or_, and_, update
from sqlalchemy.dialects.mysql import insert
from models.index_task import IndexTask, IndexState, IndexControl


def utcnow():
    return datetime.now(timezone.utc).replace(tzinfo=None)


async def enqueue(session, version, news_id):
    if type(news_id) is not int or news_id <= 0:
        raise ValueError("Invalid news id")
    statement = insert(IndexTask).values(index_version=version, news_id=news_id,
        generation=1, state="pending", attempts=0, available_at=utcnow())
    await session.execute(statement.on_duplicate_key_update(
        generation=IndexTask.generation + 1, state="pending", attempts=0,
        available_at=utcnow(), lease_until=None, lease_token=None, error_code=None))


async def source_write(session, news, version, alias, *, delete=False):
    """Caller owns commit/rollback. Cooperative maintenance gate shares this transaction."""
    with session.no_autoflush:
        control = (await session.execute(select(IndexControl).where(
            IndexControl.alias == alias).with_for_update())).scalar_one()
    if control.maintenance:
        raise RuntimeError("Index rebuild maintenance is active")
    if control.active_version is not None and control.active_version != version:
        raise ValueError("Writer index version is no longer active")
    if delete:
        await session.delete(news)
    else:
        session.add(news)
    await session.flush()
    await enqueue(session, version, news.id)


class TaskQueue:
    def __init__(self, sessions, version, alias, lease_seconds=300):
        if type(lease_seconds) is not int or not 1 <= lease_seconds <= 3600:
            raise ValueError("Invalid lease duration")
        self.sessions, self.version, self.alias = sessions, version, alias
        self.lease_seconds = lease_seconds

    @asynccontextmanager
    async def mutex(self):
        engine = self.sessions.kw["bind"]
        async with engine.connect() as connection:
            connection = await connection.execution_options(isolation_level="AUTOCOMMIT")
            name = "news_index:" + sha256(self.alias.encode()).hexdigest()[:48]
            acquired = await connection.scalar(text("SELECT GET_LOCK(:name, 0)"), {"name": name})
            if acquired != 1:
                raise RuntimeError("Index worker or rebuild already active")
            try:
                yield
            finally:
                await connection.execute(text("SELECT RELEASE_LOCK(:name)"), {"name": name})

    @asynccontextmanager
    async def freeze_source_writes(self):
        """Hold a MySQL read lock on news for the complete rebuild cutover."""
        engine = self.sessions.kw["bind"]
        async with engine.connect() as connection:
            connection = await connection.execution_options(isolation_level="AUTOCOMMIT")
            original_timeout = await connection.scalar(text("SELECT @@SESSION.lock_wait_timeout"))
            locked = False
            try:
                await connection.execute(text("SET SESSION lock_wait_timeout=10"))
                await connection.execute(text("LOCK TABLES news READ"))
                locked = True
                yield
            finally:
                try:
                    if locked:
                        await connection.execute(text("UNLOCK TABLES"))
                    await connection.execute(text("SET SESSION lock_wait_timeout=:timeout"),
                                             {"timeout": original_timeout})
                except BaseException:
                    # Never return a potentially locked or altered session to the pool.
                    await connection.invalidate()
                    raise

    async def initialize(self):
        async with self.sessions.begin() as session:
            statement = insert(IndexControl).values(alias=self.alias, maintenance=False)
            await session.execute(statement.on_duplicate_key_update(alias=self.alias))

    async def claim(self):
        now = utcnow()
        async with self.sessions.begin() as session:
            control = await session.get(IndexControl, self.alias)
            if control.maintenance:
                return None
            row = (await session.execute(select(IndexTask).where(
                IndexTask.index_version == self.version,
                or_(and_(IndexTask.state == "pending", IndexTask.available_at <= now),
                    and_(IndexTask.state == "leased", IndexTask.lease_until <= now))
            ).order_by(IndexTask.available_at, IndexTask.news_id)
                .with_for_update(skip_locked=True).limit(1))).scalar_one_or_none()
            if row is None:
                return None
            if row.attempts >= 4:
                row.state = "failed"
                row.lease_token = None
                row.lease_until = None
                row.error_code = "lease_attempts_exhausted"
                return None
            token = uuid4().hex
            row.state, row.lease_token = "leased", token
            row.lease_until = now + timedelta(seconds=self.lease_seconds)
            row.attempts += 1
            return dict(news_id=row.news_id, token=token, generation=row.generation, attempts=row.attempts)

    async def finish(self, task, revision, points):
        async with self.sessions.begin() as session:
            row = await session.get(IndexTask, (self.version, task["news_id"]), with_for_update=True)
            if (row.lease_token != task["token"] or row.generation != task["generation"]
                    or row.state != "leased" or row.lease_until < utcnow()):
                return False
            row.state, row.lease_token, row.lease_until = "done", None, None
            statement = insert(IndexState).values(index_version=self.version, news_id=task["news_id"],
                                                 source_revision=revision, points=points)
            await session.execute(statement.on_duplicate_key_update(source_revision=revision, points=points))
            return True

    async def fail(self, task, code):
        async with self.sessions.begin() as session:
            row = await session.get(IndexTask, (self.version, task["news_id"]), with_for_update=True)
            if row.lease_token != task["token"] or row.generation != task["generation"]:
                return
            row.error_code = code
            row.lease_until, row.lease_token = None, None
            if row.attempts >= 4:
                row.state = "failed"
            else:
                row.state = "pending"
                row.available_at = utcnow() + timedelta(seconds=(5, 15, 45)[row.attempts - 1])

    async def retry(self, news_id):
        async with self.sessions.begin() as session:
            await enqueue(session, self.version, news_id)
