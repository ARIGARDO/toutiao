"""Additive indexing tables. Source News metadata remains authoritative."""
from datetime import datetime
from sqlalchemy import String, Integer, BigInteger, DateTime, Boolean, Text
from sqlalchemy.dialects.mysql import DATETIME
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column


class IndexBase(DeclarativeBase):
    pass


class IndexTask(IndexBase):
    __tablename__ = "news_index_task"
    index_version: Mapped[str] = mapped_column(String(161), primary_key=True)
    news_id: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    generation: Mapped[int] = mapped_column(Integer, default=1)
    state: Mapped[str] = mapped_column(String(20), default="pending")
    attempts: Mapped[int] = mapped_column(Integer, default=0)
    available_at: Mapped[datetime] = mapped_column(DATETIME(fsp=6))
    lease_until: Mapped[datetime | None] = mapped_column(DATETIME(fsp=6), nullable=True)
    lease_token: Mapped[str | None] = mapped_column(String(32), nullable=True)
    error_code: Mapped[str | None] = mapped_column(String(161), nullable=True)


class IndexState(IndexBase):
    __tablename__ = "news_index_state"
    index_version: Mapped[str] = mapped_column(String(161), primary_key=True)
    news_id: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    source_revision: Mapped[str] = mapped_column(String(64))
    points: Mapped[int] = mapped_column(Integer)


class IndexControl(IndexBase):
    __tablename__ = "news_index_control"
    alias: Mapped[str] = mapped_column(String(80), primary_key=True)
    maintenance: Mapped[bool] = mapped_column(Boolean, default=False)
    active_version: Mapped[str | None] = mapped_column(String(161), nullable=True)
