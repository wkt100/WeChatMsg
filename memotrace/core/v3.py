'''微信 3.x 适配：MSG*.db 单表结构，用 SQL 别名输出与 V4 相同的列名，上层无需改动。'''
from __future__ import annotations

import heapq
import re
import sqlite3
from itertools import islice
from pathlib import Path
from typing import Iterator, List, Optional

from .db import open_readonly
from .models import MsgType, RawMessage, decode_blob
from .v3_content import decode_v3_xml, group_sender

_SHARD = re.compile(r'^MSG(\d+)\.db$')
_XML_BODY_TYPES = {MsgType.IMAGE, MsgType.VIDEO, MsgType.AUDIO, MsgType.EMOJI, MsgType.POSITION}

# Type=49 的应用消息按 SubType 映射到 V4 的类型编号
_TYPE_SQL = (
    'CASE WHEN Type = 10000 AND SubType = 4 THEN %d WHEN Type = 49 THEN CASE SubType '
    'WHEN 0 THEN %d WHEN 1 THEN 2 WHEN 6 THEN %d WHEN 5 THEN %d WHEN 4 THEN %d WHEN 3 THEN %d WHEN 76 THEN %d '
    'WHEN 17 THEN %d WHEN 57 THEN %d WHEN 19 THEN %d WHEN 33 THEN %d WHEN 36 THEN %d WHEN 51 THEN %d '
    'WHEN 2000 THEN %d WHEN 2001 THEN %d ELSE 49 END ELSE Type END'
) % (MsgType.PAT, MsgType.FILE, MsgType.FILE, MsgType.LINK, MsgType.LINK, MsgType.MUSIC, MsgType.MUSIC,
     MsgType.SYSTEM, MsgType.QUOTE, MsgType.MERGED, MsgType.APPLET, MsgType.APPLET, MsgType.WECHAT_VIDEO,
     MsgType.TRANSFER, MsgType.RED_ENVELOPE)

_COLUMNS = (
    'localId AS local_id, MsgSvrID AS server_id, ' + _TYPE_SQL + ' AS local_type, Sequence AS sort_seq, '
    "CASE WHEN IsSender = 1 THEN ? WHEN StrTalker LIKE '%@chatroom' THEN '' ELSE StrTalker END AS sender_username, "
    'IsSender AS is_sender, CreateTime AS create_time, Status AS status, StrContent AS message_content, '
    'CompressContent AS compress_content, '
)


def raw_message(row, talker: str) -> RawMessage:
    is_sender = row['is_sender'] == 1
    sender = row['sender_username'] or ''
    extra = row['packed_info_data']
    if not is_sender and talker.endswith('@chatroom'):
        sender = group_sender(extra)
    content = decode_blob(row['message_content'])
    compressed = decode_v3_xml(row['compress_content'])
    # 部分老版本把未压缩的 XML 放在 StrContent，此时也清理无效控制字符。
    if compressed is None and content.lstrip().startswith('<'):
        compressed = decode_v3_xml(content)
    if compressed is not None and row['local_type'] in _XML_BODY_TYPES:
        content = compressed.decode('utf-8')
    return RawMessage(
        local_id=row['local_id'], server_id=row['server_id'], sort_seq=row['sort_seq'], local_type=row['local_type'],
        talker=talker, sender=sender, is_sender=is_sender, create_time=row['create_time'], status=row['status'],
        content=content, compress_content=compressed, packed_info=extra,
    )


def find_v3_shards(directory) -> List[Path]:
    found = []
    for p in Path(directory).iterdir():
        m = _SHARD.match(p.name)
        if m:
            found.append((int(m.group(1)), p))
    return [p for _, p in sorted(found)]


def _key(row):
    return (row['sort_seq'], row['local_id'])


class MessageShardsV3:
    '''与 MessageShards 接口一致：iter_messages / page_before / page_after / seek_time / find_by_server_id。'''

    def __init__(self, msg_dir, me: str):
        self.me = me
        self.paths = find_v3_shards(msg_dir)
        self._conns = []
        self._extra_cols = {}
        try:
            for p in self.paths:
                self._conns.append(open_readonly(p))
            # TalkerId 是各分片自己 Name2ID 表的 rowid，同一会话在不同分片里取值不同，必须逐分片缓存
            self._tid = [self._load_tids(c) for c in self._conns]
            self._extra_cols = {
                c: ('CASE WHEN Type = 3 OR (IsSender = 0 AND StrTalker LIKE \'%@chatroom\') THEN BytesExtra END'
                    if any(row['name'].lower() == 'bytesextra' for row in c.execute('PRAGMA table_info(MSG)'))
                    else 'NULL')
                for c in self._conns
            }
        except Exception:
            self.close()
            raise

    @staticmethod
    def _load_tids(conn) -> dict:
        try:
            return dict((u, r) for r, u in conn.execute('SELECT rowid, UsrName FROM Name2ID'))
        except sqlite3.OperationalError:  # 缺少 Name2ID 表：该分片视为没有任何会话
            return {}

    def _tid_for(self, i: int, username: str) -> Optional[int]:
        return self._tid[i].get(username)

    def close(self) -> None:
        for c in self._conns:
            c.close()
        self._conns = []
        self._extra_cols.clear()

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        self.close()

    def _query(self, conn, where: str, args: list, tail: str = ''):
        sql = 'SELECT ' + _COLUMNS + self._extra_cols[conn] + ' AS packed_info_data FROM MSG WHERE ' + where + tail
        return conn.execute(sql, [self.me] + args)

    def iter_messages(self, username: str, start: Optional[int] = None, end: Optional[int] = None,
                      batch: int = 2000) -> Iterator[sqlite3.Row]:
        def stream(conn, tid):
            where, args = 'TalkerId = ?', [tid]
            if start is not None:
                where += ' AND CreateTime >= ?'
                args.append(start)
            if end is not None:
                where += ' AND CreateTime <= ?'
                args.append(end)
            cur = self._query(conn, where, args, ' ORDER BY Sequence, localId')
            while True:
                rows = cur.fetchmany(batch)
                if not rows:
                    return
                yield from rows
        streams = [stream(c, self._tid_for(i, username)) for i, c in enumerate(self._conns)
                   if self._tid_for(i, username) is not None]
        return heapq.merge(*streams, key=_key)

    def page_before(self, username: str, before_sort_seq: Optional[int] = None, limit: int = 50) -> List[sqlite3.Row]:
        pages = []
        for i, conn in enumerate(self._conns):
            tid = self._tid_for(i, username)
            if tid is None:
                continue
            where, args = 'TalkerId = ?', [tid]
            if before_sort_seq is not None:
                where += ' AND Sequence < ?'
                args.append(before_sort_seq)
            args.append(limit)
            pages.append(self._query(conn, where, args, ' ORDER BY Sequence DESC, localId DESC LIMIT ?').fetchall())
        return list(islice(heapq.merge(*pages, key=_key, reverse=True), limit))

    def page_after(self, username: str, after_sort_seq: int, limit: int = 50) -> List[sqlite3.Row]:
        pages = []
        for i, conn in enumerate(self._conns):
            tid = self._tid_for(i, username)
            if tid is None:
                continue
            args = [tid, after_sort_seq, limit]
            pages.append(self._query(conn, 'TalkerId = ? AND Sequence > ?', args,
                                     ' ORDER BY Sequence, localId LIMIT ?').fetchall())
        return list(islice(heapq.merge(*pages, key=_key), limit))

    def seek_time(self, username: str, ts: int) -> Optional[int]:
        best_after, best_last = None, None
        for i, conn in enumerate(self._conns):
            tid = self._tid_for(i, username)
            if tid is None:
                continue
            r = conn.execute('SELECT MIN(Sequence) FROM MSG WHERE TalkerId = ? AND CreateTime >= ?', (tid, ts)).fetchone()
            if r and r[0] is not None and (best_after is None or r[0] < best_after):
                best_after = r[0]
            r = conn.execute('SELECT MAX(Sequence) FROM MSG WHERE TalkerId = ?', (tid,)).fetchone()
            if r and r[0] is not None and (best_last is None or r[0] > best_last):
                best_last = r[0]
        return best_after if best_after is not None else best_last

    def find_by_server_id(self, username: str, server_id: int) -> Optional[sqlite3.Row]:
        for i, conn in enumerate(self._conns):
            tid = self._tid_for(i, username)
            if tid is None:
                continue
            row = self._query(conn, 'TalkerId = ? AND MsgSvrID = ?', [tid, server_id]).fetchone()
            if row:
                return row
        return None


def load_contacts_v3(db_path):
    '''读取 MicroMsg.db 的 Contact 与 ContactHeadImgUrl 表，输出与 V4 相同的 ContactBook。'''
    from .contacts import Contact, ContactBook
    if not Path(db_path).is_file():
        return ContactBook({})
    sql = ('SELECT UserName, Alias, Type, Remark, NickName, SmallHeadImgUrl, BigHeadImgUrl FROM Contact')
    conn = open_readonly(db_path)
    try:
        avatars = {}
        if conn.execute("SELECT name FROM sqlite_master WHERE type='table' AND name='ContactHeadImgUrl'").fetchone():
            for row in conn.execute('SELECT usrName, smallHeadImgUrl, bigHeadImgUrl FROM ContactHeadImgUrl'):
                url = row['smallHeadImgUrl'] or row['bigHeadImgUrl'] or ''
                if row['usrName'] and url:
                    avatars[row['usrName']] = url
        contacts = {}
        for row in conn.execute(sql):
            name = row['UserName']
            if not name:
                continue
            contacts[name] = Contact(
                username=name,
                alias=row['Alias'] or '',
                remark=row['Remark'] or '',
                nick_name=row['NickName'] or '',
                avatar_url=row['SmallHeadImgUrl'] or row['BigHeadImgUrl'] or avatars.get(name, ''),
                local_type=row['Type'] or 0,
            )
        return ContactBook(contacts)
    finally:
        conn.close()


def load_sessions_v3(db_path, book):
    '''读取 MicroMsg.db 的 Session 表，按 nOrder 倒序，输出与 V4 相同的 Session 列表。'''
    from .sessions import Session
    if not Path(db_path).is_file():
        return []
    sql = 'SELECT strUsrName, nUnReadCount, strContent, nTime FROM Session ORDER BY nOrder DESC'
    conn = open_readonly(db_path)
    try:
        result = []
        for row in conn.execute(sql):
            name = row['strUsrName']
            if not name:
                continue
            content = row['strContent']
            if isinstance(content, bytes):
                content = content.decode('utf-8', errors='replace')
            result.append(Session(
                username=name,
                name=book.display_name(name),
                unread=row['nUnReadCount'] or 0,
                last_time=row['nTime'] or 0,
                summary=content or '',
                is_group=name.endswith('@chatroom'),
            ))
        return result
    finally:
        conn.close()
