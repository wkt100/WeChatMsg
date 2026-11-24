'''全文搜索：旁路 FTS5 索引（trigram），不改动原库。少于三个字的查询退回 LIKE。'''
from __future__ import annotations

import sqlite3
from dataclasses import dataclass
from typing import Iterable, List, Optional

TEXT_KINDS = {'text', 'link', 'file', 'quote', 'position', 'transfer', 'merged', 'music', 'applet', 'wechat_video'}


@dataclass(frozen=True, slots=True)
class Hit:
    sort_seq: int
    create_time: int
    snippet: str


class SearchIndex:
    def __init__(self, path=':memory:'):
        self.conn = sqlite3.connect(path, check_same_thread=False)
        self.conn.execute(
            "CREATE VIRTUAL TABLE IF NOT EXISTS idx USING fts5("
            "text, talker UNINDEXED, sort_seq UNINDEXED, create_time UNINDEXED, tokenize='trigram')")

    def close(self) -> None:
        self.conn.close()

    def clear(self, talker: str) -> None:
        self.conn.execute('DELETE FROM idx WHERE talker = ?', (talker,))
        self.conn.commit()

    def add(self, talker: str, messages: Iterable) -> int:
        '''messages 为 ParsedMessage 流；只索引文本类消息的摘要。返回写入条数。'''
        rows = [(m.text, talker, m.sort_seq, m.create_time)
                for m in messages if m.kind in TEXT_KINDS and m.text]
        self.conn.executemany('INSERT INTO idx(text, talker, sort_seq, create_time) VALUES (?,?,?,?)', rows)
        self.conn.commit()
        return len(rows)

    def has(self, talker: str) -> bool:
        return self.conn.execute('SELECT 1 FROM idx WHERE talker = ? LIMIT 1', (talker,)).fetchone() is not None

    def search(self, talker: str, query: str, limit: int = 50) -> List[Hit]:
        query = query.strip()
        if not query:
            return []
        if len(query) >= 3:
            phrase = '"' + query.replace('"', '""') + '"'
            sql = ('SELECT sort_seq, create_time, text FROM idx WHERE idx MATCH ? AND talker = ? '
                   'ORDER BY sort_seq DESC LIMIT ?')
            args = (phrase, talker, limit)
        else:
            like = '%' + query.replace('\\', '\\\\').replace('%', '\\%').replace('_', '\\_') + '%'
            sql = ("SELECT sort_seq, create_time, text FROM idx WHERE talker = ? AND text LIKE ? ESCAPE '\\' "
                   'ORDER BY sort_seq DESC LIMIT ?')
            args = (talker, like, limit)
        return [Hit(r[0], r[1], r[2][:120]) for r in self.conn.execute(sql, args)]
