'''视频定位：只读查询 hardlink.db 的 video_hardlink_info_v3，还原文件相对路径。路径各段先校验，再由调用方经 safe_join 限制在数据目录内。'''
from __future__ import annotations

import sqlite3
from pathlib import Path
from typing import Optional

from .db import open_readonly

VIDEO_ROOT = ('msg', 'video')


def _varint(buf: bytes, pos: int):
    result = shift = 0
    while pos < len(buf) and shift < 64:
        b = buf[pos]
        pos += 1
        result |= (b & 0x7F) << shift
        if not b & 0x80:
            return result, pos
        shift += 7
    raise ValueError('bad varint')


def parse_dir3(buf: Optional[bytes]) -> str:
    '''最小 protobuf 读取：只取字段 1（dir3，字符串），其余字段按线格式跳过；数据畸形返回空串。'''
    if not buf:
        return ''
    buf = bytes(buf)
    pos = 0
    try:
        while pos < len(buf):
            tag, pos = _varint(buf, pos)
            field, wire = tag >> 3, tag & 7
            if wire == 0:
                _, pos = _varint(buf, pos)
            elif wire == 1:
                pos += 8
            elif wire == 5:
                pos += 4
            elif wire == 2:
                length, pos = _varint(buf, pos)
                if pos + length > len(buf):
                    return ''
                if field == 1:
                    return buf[pos:pos + length].decode('utf-8')
                pos += length
            else:
                return ''
    except (ValueError, UnicodeDecodeError):
        return ''
    return ''


def safe_segment(name) -> bool:
    '''路径单段：非空，不含分隔符、冒号、空字节，也不是 . 或 ..'''
    if not name or not isinstance(name, str) or name in ('.', '..'):
        return False
    return not any(c in name for c in '/\\:\x00')


class HardlinkStore:
    def __init__(self, db_path):
        p = Path(db_path)
        self._conn = open_readonly(p) if p.is_file() else None

    def close(self) -> None:
        if self._conn is not None:
            self._conn.close()
            self._conn = None

    def video_path(self, md5: str) -> Optional[Path]:
        '''返回视频相对数据目录的路径；没有记录或任何一段不安全返回 None。'''
        if self._conn is None:
            return None
        sql = ('SELECT type, file_name, d1.username, d2.username, extra_buffer FROM video_hardlink_info_v3 '
               'JOIN dir2id AS d1 ON d1.rowid = dir1 '
               'LEFT JOIN dir2id AS d2 ON d2.rowid = dir2 AND dir2 != 0 WHERE md5 = ? LIMIT 1')
        try:
            row = self._conn.execute(sql, (md5,)).fetchone()
        except sqlite3.OperationalError:
            return None
        if row is None:
            return None
        kind, file_name, dir1, dir2, extra = row[0], row[1], row[2], row[3], row[4]
        if kind == 5:
            parts = [dir1, dir2, 'Rec', parse_dir3(extra), 'V', file_name]
        else:
            parts = [dir1, file_name]
        if not all(safe_segment(s) for s in parts):
            return None
        return Path(*VIDEO_ROOT, *parts)
