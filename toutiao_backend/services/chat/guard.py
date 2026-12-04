"""Process-local irrevocable commit fence for one running request."""
from contextlib import contextmanager
from contextvars import ContextVar
from threading import Lock

_current=ContextVar('chat_request_guard',default=None)


class RequestGuard:
    def __init__(self,request_id):
        self.request_id=request_id
        self._lock=Lock()
        self._state='active'

    def revoke(self):
        with self._lock:
            uncertain=self._state=='committing'
            self._state='revoked'
            return uncertain

    def check(self,request_id):
        with self._lock:
            if self.request_id!=request_id or self._state!='active':
                raise RuntimeError('request commit revoked')

    def begin_commit(self,request_id):
        with self._lock:
            if self.request_id!=request_id or self._state!='active':
                raise RuntimeError('request commit revoked')
            self._state='committing'


@contextmanager
def guard_scope(guard):
    token=_current.set(guard)
    try: yield
    finally: _current.reset(token)


def check_request(request_id):
    guard=_current.get()
    if guard is None: raise RuntimeError('request commit guard required')
    guard.check(request_id)


def begin_commit(request_id):
    guard=_current.get()
    if guard is None: raise RuntimeError('request commit guard required')
    guard.begin_commit(request_id)
