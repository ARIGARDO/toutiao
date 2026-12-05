"""Durable request state; terminal partial text is private and unverified."""
from datetime import datetime
from sqlalchemy import DateTime, ForeignKey, String, Text, UniqueConstraint
from sqlalchemy.orm import Mapped, mapped_column
from models.users import Base
from models.conversation import uid,utcnow


class ChatRequestState(Base):
    __tablename__='ai_chat_request'
    __table_args__=(UniqueConstraint('user_id','key_digest',name='uq_ai_request_user_key'),)
    id: Mapped[str]=mapped_column(String(32),primary_key=True,default=uid)
    user_id: Mapped[int]=mapped_column(ForeignKey('user.id',ondelete='CASCADE'),nullable=False)
    conversation_id: Mapped[str]=mapped_column(ForeignKey('ai_conversation.id',ondelete='CASCADE'),nullable=False)
    key_digest: Mapped[str]=mapped_column(String(64),nullable=False)
    request_digest: Mapped[str]=mapped_column(String(64),nullable=False)
    status: Mapped[str]=mapped_column(String(16),nullable=False,default='pending')
    answer_version_id: Mapped[str | None]=mapped_column(String(32),nullable=True)
    result_code: Mapped[str | None]=mapped_column(String(40),nullable=True)
    partial_text: Mapped[str | None]=mapped_column(Text,nullable=True)
    created_at: Mapped[datetime]=mapped_column(DateTime,nullable=False,default=utcnow)
    updated_at: Mapped[datetime]=mapped_column(DateTime,nullable=False,default=utcnow,onupdate=utcnow)
