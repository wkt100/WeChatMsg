'''会话列表：读取 SessionTable，按最近活动倒序。'''
from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import List

from .contacts import ContactBook
from .db import open_readonly
from .models import decode_blob


@dataclass(frozen=True, slots=True)
class Session:
    username: str
    name: str
    unread: int
    last_time: int
    summary: str
    is_group: bool


def load_sessions(db_path, book: ContactBook) -> List[Session]:
    if not Path(db_path).exists():
        return []
    sql = ('SELECT username, unread_count, summary, last_timestamp FROM SessionTable '
           'ORDER BY sort_timestamp DESC')
    conn = open_readonly(db_path)
    try:
        result = []
        for row in conn.execute(sql):
            username = row['username']
            if not username:
                continue
            try:
                summary = decode_blob(row['summary'])
            except Exception:
                summary = ''
            result.append(Session(
                username=username,
                name=book.display_name(username),
                unread=row['unread_count'] or 0,
                last_time=row['last_timestamp'] or 0,
                summary=summary,
                is_group=username.endswith('@chatroom'),
            ))
        return result
    finally:
        conn.close()
