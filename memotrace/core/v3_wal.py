"""Apply the committed prefix of a WeChat 3.x WAL to a staged plaintext database."""
from __future__ import annotations

import hashlib
import hmac
import struct
from pathlib import Path

from .decrypt import PAGE_SIZE, SQLITE_HEADER, _cbc_decrypt

_HEADER = struct.Struct('>8I')
_FRAME = struct.Struct('>6I')
_MASK = 0xffffffff


class WalError(Exception):
    pass


def _checksum(data, order, state=(0, 0)):
    first, second = state
    for left, right in struct.iter_unpack(order + 'II', data):
        first = (first + left + second) & _MASK
        second = (second + right + first) & _MASK
    return first, second


def _committed_frames(wal):
    header = wal.read(32)
    if not header:
        return {}, 0
    if len(header) != 32:
        raise WalError('WAL 文件头不完整')
    magic, version, size, _, salt_a, salt_b, check_a, check_b = _HEADER.unpack(header)
    if magic not in (0x377f0682, 0x377f0683) or version != 3007000 or size != PAGE_SIZE:
        raise WalError('WAL 格式不支持')
    order = '<' if magic == 0x377f0682 else '>'
    state = _checksum(header[:24], order)
    if state != (check_a, check_b):
        raise WalError('WAL 文件头校验失败')
    committed, pending, page_count = {}, {}, 0
    while frame := wal.read(24 + size):
        if len(frame) != 24 + size:
            break
        page, commit_size, frame_a, frame_b, check_a, check_b = _FRAME.unpack_from(frame)
        if not page or (frame_a, frame_b) != (salt_a, salt_b):
            break
        state = _checksum(frame[24:], order, _checksum(frame[:8], order, state))
        if state != (check_a, check_b):
            break
        pending[page] = wal.tell() - size
        if commit_size:
            committed.update(pending)
            pending.clear()
            if commit_size < page_count:
                committed = {number: offset for number, offset in committed.items() if number <= commit_size}
            page_count = commit_size
    return committed, page_count


def merge_v3_wal(source: Path, target: Path, key_hex: str) -> None:
    path = source.with_name(source.name + '-wal')
    try:
        wal = path.open('rb')
    except FileNotFoundError:
        return
    with wal:
        pages, page_count = _committed_frames(wal)
        if not page_count:
            return
        with source.open('rb') as database:
            salt = database.read(16)
        key = hashlib.pbkdf2_hmac('sha1', bytes.fromhex(key_hex), salt, 64000, 32)
        mac_key = hashlib.pbkdf2_hmac('sha1', key, bytes(byte ^ 0x3a for byte in salt), 2, 32)
        with target.open('r+b') as copy:
            copy.seek(0, 2)
            base_pages = copy.tell() // PAGE_SIZE
            if page_count > base_pages + len(pages):
                raise WalError('WAL 缺少扩展数据库所需的页')
            for number, offset in pages.items():
                if number > page_count:
                    continue
                wal.seek(offset)
                encrypted = wal.read(PAGE_SIZE)
                skip = 16 if number == 1 else 0
                expected = hmac.digest(mac_key, encrypted[skip:-32] + struct.pack('<I', number), 'sha1')
                if len(encrypted) != PAGE_SIZE or not hmac.compare_digest(expected, encrypted[-32:-12]):
                    raise WalError(f'WAL 第 {number} 页完整性校验失败')
                data = _cbc_decrypt(key, encrypted[-48:-32], encrypted[skip:-48])
                copy.seek((number - 1) * PAGE_SIZE)
                copy.write((SQLITE_HEADER if skip else b'') + data + encrypted[-48:])
            # 只在 WAL 记录的库更大时扩展，不能截断主库已有的页
            if page_count * PAGE_SIZE > copy.tell():
                copy.truncate(page_count * PAGE_SIZE)
