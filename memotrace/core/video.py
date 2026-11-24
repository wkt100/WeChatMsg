'''视频分段读取：解析单区间 Range 请求，按区间流式读取文件，不把整个视频载入内存。'''
from __future__ import annotations

import re
from pathlib import Path
from typing import Iterator, Optional, Tuple

CHUNK = 256 * 1024
_RANGE = re.compile(r'^bytes=(\d*)-(\d*)$')


class RangeNotSatisfiable(Exception):
    pass


def parse_range(header: Optional[str], size: int) -> Optional[Tuple[int, int]]:
    '''返回闭区间 (start, end)；没有 Range 头或格式不支持（如多区间）返回 None，表示整段返回；越界抛 RangeNotSatisfiable。'''
    if not header:
        return None
    m = _RANGE.match(header.strip())
    if not m:
        return None
    first, last = m.group(1), m.group(2)
    if not first and not last:
        return None
    if size <= 0:
        raise RangeNotSatisfiable()
    if not first:  # 后缀形式 bytes=-N：最后 N 字节
        n = int(last)
        if n == 0:
            raise RangeNotSatisfiable()
        return max(0, size - n), size - 1
    start = int(first)
    end = int(last) if last else size - 1
    if start >= size or end < start:
        raise RangeNotSatisfiable()
    return start, min(end, size - 1)


def iter_file(path: Path, start: int, end: int) -> Iterator[bytes]:
    '''读取闭区间 [start, end]，每次最多 CHUNK 字节。'''
    remaining = end - start + 1
    with open(path, 'rb') as f:
        f.seek(start)
        while remaining > 0:
            data = f.read(min(CHUNK, remaining))
            if not data:
                return
            remaining -= len(data)
            yield data
