'''只读数据库访问层：分片发现、只读连接、流式归并与 keyset 分页。'''
from __future__ import annotations

import hashlib
import heapq
import sqlite3
from itertools import islice
from pathlib import Path
from typing import Iterator, List, Optional

MSG_COLUMNS = ('local_id, server_id, local_type, sort_seq, Name2Id.user_name AS sender_username, '
               'create_time, status, upload_status, server_seq, origin_source, source, '
               'message_content, compress_content, packed_info_data')
_FROM = ' AS msg JOIN Name2Id ON msg.real_sender_id = Name2Id.rowid'


def open_readonly(path) -> sqlite3.Connection:
    '''以只读方式打开数据库，绝不写入原库。'''
    uri = Path(path).resolve().as_uri() + '?mode=ro'
    conn = sqlite3.connect(uri, uri=True, check_same_thread=False, timeout=5)
    conn.row_factory = sqlite3.Row
    conn.execute('PRAGMA query_only=ON')
    return conn


def find_shards(directory, stem: str) -> List[Path]:
    '''按精确的 stem_N.db 命名发现分片库，并按 N 数值排序。'''
    found = []
    for p in Path(directory).iterdir():
        name = p.name
        if name.startswith(stem + '_') and name.endswith('.db'):
            idx = name[len(stem) + 1:-3]
            if idx.isdigit():
                found.append((int(idx), p))
    return [p for _, p in sorted(found)]


def msg_table(username: str) -> str:
    '''V4 每个会话一张表：Msg_<md5(username)>。表名只含十六进制，可安全拼接进 SQL。'''
    return 'Msg_' + hashlib.md5(username.encode('utf-8')).hexdigest()


def _sort_key(row):
    return (row['sort_seq'], row['local_id'])


class MessageShards:
    '''V4 消息分片库集合（message_0.db、message_1.db ...），只读。'''

    def __init__(self, message_dir):
        self.paths = find_shards(message_dir, 'message')
        self._conns = [open_readonly(p) for p in self.paths]

    def close(self) -> None:
        for conn in self._conns:
            conn.close()
        self._conns = []

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        self.close()

    def _with_table(self, username: str):
        table = msg_table(username)
        sql = 'SELECT 1 FROM sqlite_master WHERE type=? AND name=?'
        return [(c, table) for c in self._conns if c.execute(sql, ('table', table)).fetchone()]

    @staticmethod
    def _stream(conn, table, start, end, batch) -> Iterator[sqlite3.Row]:
        conds, args = [], []
        if start is not None:
            conds.append('create_time >= ?')
            args.append(start)
        if end is not None:
            conds.append('create_time <= ?')
            args.append(end)
        where = (' WHERE ' + ' AND '.join(conds)) if conds else ''
        sql = 'SELECT ' + MSG_COLUMNS + ' FROM ' + table + _FROM + where + ' ORDER BY sort_seq, local_id'
        cur = conn.execute(sql, args)
        while True:
            rows = cur.fetchmany(batch)
            if not rows:
                return
            yield from rows

    def iter_messages(self, username: str, start: Optional[int] = None, end: Optional[int] = None,
                      batch: int = 2000) -> Iterator[sqlite3.Row]:
        '''按 (sort_seq, local_id) 升序流式产出；时间范围为闭区间 [start, end]（秒级时间戳）。'''
        streams = [self._stream(c, t, start, end, batch) for c, t in self._with_table(username)]
        return heapq.merge(*streams, key=_sort_key)

    def page_before(self, username: str, before_sort_seq: Optional[int] = None,
                    limit: int = 50) -> List[sqlite3.Row]:
        '''keyset 分页：取 sort_seq 小于游标的最新 limit 条，返回新到旧；传 None 取最新一页。'''
        pages = []
        for conn, table in self._with_table(username):
            where = ' WHERE sort_seq < ?' if before_sort_seq is not None else ''
            args = [before_sort_seq] if before_sort_seq is not None else []
            args.append(limit)
            sql = ('SELECT ' + MSG_COLUMNS + ' FROM ' + table + _FROM + where +
                   ' ORDER BY sort_seq DESC, local_id DESC LIMIT ?')
            pages.append(conn.execute(sql, args).fetchall())
        return list(islice(heapq.merge(*pages, key=_sort_key, reverse=True), limit))

    def page_after(self, username: str, after_sort_seq: int, limit: int = 50) -> List[sqlite3.Row]:
        '''keyset 分页：取 sort_seq 大于游标的最早 limit 条，按时间正序返回。'''
        pages = []
        for conn, table in self._with_table(username):
            sql = ('SELECT ' + MSG_COLUMNS + ' FROM ' + table + _FROM + ' WHERE sort_seq > ?'
                   ' ORDER BY sort_seq, local_id LIMIT ?')
            pages.append(conn.execute(sql, (after_sort_seq, limit)).fetchall())
        return list(islice(heapq.merge(*pages, key=_sort_key), limit))

    def seek_time(self, username: str, ts: int) -> Optional[int]:
        '''返回 create_time 不早于 ts 的第一条消息的 sort_seq；没有则返回最新一条的 sort_seq，会话为空返回 None。'''
        best_after, best_last = None, None
        for conn, table in self._with_table(username):
            r = conn.execute('SELECT sort_seq FROM ' + table + ' WHERE create_time >= ? ORDER BY sort_seq LIMIT 1',
                             (ts,)).fetchone()
            if r and (best_after is None or r[0] < best_after):
                best_after = r[0]
            r = conn.execute('SELECT MAX(sort_seq) FROM ' + table).fetchone()
            if r and r[0] is not None and (best_last is None or r[0] > best_last):
                best_last = r[0]
        return best_after if best_after is not None else best_last

    def find_by_server_id(self, username: str, server_id: int) -> Optional[sqlite3.Row]:
        for conn, table in self._with_table(username):
            sql = 'SELECT ' + MSG_COLUMNS + ' FROM ' + table + _FROM + ' WHERE server_id = ?'
            row = conn.execute(sql, (server_id,)).fetchone()
            if row:
                return row
        return None


class VoiceStore:
    '''V4 语音原始数据：message/media_N.db 的 VoiceInfo 表，按 svr_id（即消息的 server_id）读取 silk，只读。'''

    def __init__(self, message_dir, version: int = 4):
        directory = Path(message_dir)
        if version == 3:
            paths = sorted({*directory.glob('MediaMSG*.db'), *(directory / 'Multi').glob('MediaMSG*.db')})
            self._query = 'SELECT Buf FROM Media WHERE Reserved0 = ?'
        else:
            paths = find_shards(directory, 'media') if directory.is_dir() else []
            self._query = 'SELECT voice_data FROM VoiceInfo WHERE svr_id = ?'
        self._conns = [open_readonly(path) for path in paths]

    def close(self) -> None:
        for conn in self._conns:
            conn.close()
        self._conns = []

    def get(self, server_id: int) -> Optional[bytes]:
        for conn in self._conns:
            try:
                row = conn.execute(self._query, (server_id,)).fetchone()
            except sqlite3.OperationalError:  # 该分片没有 VoiceInfo 表
                continue
            if row and row[0]:
                return bytes(row[0])
        return None
