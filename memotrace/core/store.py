'''ChatStore：串联只读分片库、联系人预载入与解析层，提供分页与流式读取。'''
from __future__ import annotations

from dataclasses import dataclass, replace
from pathlib import Path
from typing import Dict, Iterator, List, Optional

from .contacts import ContactBook, load_contacts
from .db import MessageShards
from .models import RawMessage
from .parsers import ParsedMessage, parse_message


@dataclass(frozen=True, slots=True)
class Page:
    messages: List[ParsedMessage]  # 按时间正序
    next_cursor: Optional[int]  # 继续向前翻页用的 sort_seq；None 表示没有更早的消息


class ChatStore:
    '''db_dir 为解密后的 db_storage 目录；me 为自己的 wxid。'''

    def __init__(self, db_dir, me: str, version: int = 4):
        root = Path(db_dir)
        self.me = me
        self.version = version
        if version == 3:
            from .v3 import MessageShardsV3, load_contacts_v3, raw_message
            self._micro = root / 'MicroMsg.db'
            self.contacts: ContactBook = load_contacts_v3(self._micro)
            self.shards = MessageShardsV3(root, me)
            self._raw_message = raw_message
        else:
            self._session_db = root / 'session' / 'session.db'
            self.shards = MessageShards(root / 'message')
            contact_db = root / 'contact' / 'contact.db'
            self.contacts = load_contacts(contact_db) if contact_db.exists() else ContactBook({})
            self._raw_message = lambda row, username: RawMessage.from_row(row, username, self.me)

    def sessions(self):
        '''会话列表：V3 读 MicroMsg.db 的 Session 表，V4 读 session.db。'''
        if self.version == 3:
            from .v3 import load_sessions_v3
            sessions = load_sessions_v3(self._micro, self.contacts)
        else:
            from .sessions import load_sessions
            sessions = load_sessions(self._session_db, self.contacts)
        return [session for session in sessions if not session.username.lower().startswith('gh_')
                and session.username.lower() != 'brandsessionholder']

    def close(self) -> None:
        self.shards.close()

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        self.close()

    def _parse(self, row, username: str) -> ParsedMessage:
        return parse_message(self._raw_message(row, username), self.contacts)

    def _with_quote(self, msg: ParsedMessage, username: str, cache: Dict[int, Optional[dict]]) -> ParsedMessage:
        '''引用消息：按 server_id 精确定位原文并附上摘要，同一批内带缓存。'''
        if msg.kind != 'quote':
            return msg
        target = msg.data.get('server_id')
        if not target:
            return msg
        if target not in cache:
            row = self.shards.find_by_server_id(username, target)
            if row is None:
                cache[target] = None
            else:
                orig = self._parse(row, username)
                cache[target] = {'sort_seq': orig.sort_seq, 'sender_name': orig.sender_name, 'text': orig.text}
        found = cache[target]
        if found is None:
            return msg
        return replace(msg, data={**msg.data, 'origin': found})

    def history(self, username: str, before: Optional[int] = None, limit: int = 50) -> Page:
        '''取游标之前最新的 limit 条（before 为 None 取最新一页），按时间正序返回。'''
        rows = self.shards.page_before(username, before, limit)
        cache: Dict[int, Optional[dict]] = {}
        parsed = [self._with_quote(self._parse(r, username), username, cache) for r in reversed(rows)]
        cursor = parsed[0].sort_seq if parsed and len(rows) == limit else None
        return Page(messages=parsed, next_cursor=cursor)

    def history_after(self, username: str, after: int, limit: int = 50) -> Page:
        '''取游标之后最早的 limit 条，按时间正序返回；next_cursor 为继续向后翻页用的 sort_seq，None 表示已到最新。'''
        rows = self.shards.page_after(username, after, limit)
        cache: Dict[int, Optional[dict]] = {}
        parsed = [self._with_quote(self._parse(r, username), username, cache) for r in rows]
        cursor = parsed[-1].sort_seq if parsed and len(rows) == limit else None
        return Page(messages=parsed, next_cursor=cursor)

    def iter_parsed(self, username: str, start: Optional[int] = None,
                    end: Optional[int] = None, *, resolve_quotes: bool = True) -> Iterator[ParsedMessage]:
        '''按时间范围（闭区间）流式产出。只需要摘要时可跳过引用原文查询。'''
        cache: Dict[int, Optional[dict]] = {}
        for row in self.shards.iter_messages(username, start, end):
            message = self._parse(row, username)
            yield self._with_quote(message, username, cache) if resolve_quotes else message
