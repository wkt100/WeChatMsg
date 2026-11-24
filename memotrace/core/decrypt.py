'''微信 4.0 数据库解密：已知密钥，批量读页，首页必验 HMAC，其余页可选校验。'''
from __future__ import annotations

import hashlib
import hmac
import os
import struct
from concurrent.futures import ProcessPoolExecutor
from dataclasses import dataclass
from pathlib import Path
from typing import List, Optional

try:
    from Crypto.Cipher import AES as _AES

    def _cbc_decrypt(key: bytes, iv: bytes, data: bytes) -> bytes:
        return _AES.new(key, _AES.MODE_CBC, iv).decrypt(data)
except ImportError:  # 退回 cryptography
    from cryptography.hazmat.primitives.ciphers import Cipher, algorithms, modes

    def _cbc_decrypt(key: bytes, iv: bytes, data: bytes) -> bytes:
        dec = Cipher(algorithms.AES(key), modes.CBC(iv)).decryptor()
        return dec.update(data) + dec.finalize()

PAGE_SIZE = 4096
SALT_SIZE = 16
IV_SIZE = 16
MAC_SIZE = 64  # HMAC-SHA512
RESERVE = IV_SIZE + MAC_SIZE  # 80，恰为 AES 块的整数倍
ROUNDS = 256000
KEY_SIZE = 32
BATCH_PAGES = 256
SQLITE_HEADER = b'SQLite format 3\x00'


class DecryptError(Exception):
    pass


class KeyMismatch(DecryptError):
    pass


@dataclass(frozen=True, slots=True)
class DecryptResult:
    src: str
    dst: str
    ok: bool
    pages: int = 0
    error: Optional[str] = None


def derive_keys(key_hex: str, salt: bytes):
    '''返回 (解密密钥, HMAC 密钥)。'''
    passphrase = bytes.fromhex(key_hex.strip())
    key = hashlib.pbkdf2_hmac('sha512', passphrase, salt, ROUNDS, KEY_SIZE)
    mac_key = hashlib.pbkdf2_hmac('sha512', key, bytes(b ^ 0x3A for b in salt), 2, KEY_SIZE)
    return key, mac_key


def _check_mac(mac_key: bytes, page: bytes, page_no: int, offset: int) -> bool:
    body_end = PAGE_SIZE - RESERVE + IV_SIZE
    mac = hmac.new(mac_key, page[offset:body_end], 'sha512')
    mac.update(struct.pack('<I', page_no))
    return hmac.compare_digest(mac.digest(), page[body_end:body_end + MAC_SIZE])


def _decrypt_page(key: bytes, page: bytes, first: bool) -> bytes:
    offset = SALT_SIZE if first else 0
    iv_at = PAGE_SIZE - RESERVE
    plain = _cbc_decrypt(key, page[iv_at:iv_at + IV_SIZE], page[offset:iv_at])
    return (SQLITE_HEADER + plain if first else plain) + page[iv_at:]


def decrypt_file(key_hex: str, src, dst, verify_all: bool = False) -> DecryptResult:
    '''解密单个数据库。先写 .part，成功后替换目标；失败清理半成品，错误信息不含密钥。'''
    src, dst = Path(src), Path(dst)
    tmp = dst.with_name(dst.name + '.part')
    pages = 0
    try:
        with open(src, 'rb') as fin:
            first = fin.read(PAGE_SIZE)
            if not first:
                raise DecryptError('文件为空')
            if len(first) < PAGE_SIZE:
                raise DecryptError('文件被截断')
            key, mac_key = derive_keys(key_hex, first[:SALT_SIZE])
            if not _check_mac(mac_key, first, 1, SALT_SIZE):
                raise KeyMismatch('密钥不匹配')
            dst.parent.mkdir(parents=True, exist_ok=True)
            with open(tmp, 'wb') as fout:
                fout.write(_decrypt_page(key, first, True))
                pages = 1
                while True:
                    chunk = fin.read(PAGE_SIZE * BATCH_PAGES)
                    if not chunk:
                        break
                    if len(chunk) % PAGE_SIZE:
                        raise DecryptError('文件被截断')
                    out = []
                    for i in range(0, len(chunk), PAGE_SIZE):
                        page = chunk[i:i + PAGE_SIZE]
                        pages += 1
                        if not page.strip(b'\x00'):  # 全零页原样保留，继续处理后面的页
                            out.append(page)
                            continue
                        if verify_all and not _check_mac(mac_key, page, pages, 0):
                            raise DecryptError('第 %d 页完整性校验失败' % pages)
                        out.append(_decrypt_page(key, page, False))
                    fout.write(b''.join(out))
        os.replace(tmp, dst)
        return DecryptResult(str(src), str(dst), True, pages)
    except Exception as exc:
        tmp.unlink(missing_ok=True)
        return DecryptResult(str(src), str(dst), False, pages, '%s: %s' % (type(exc).__name__, exc))


def _task(args) -> DecryptResult:
    return decrypt_file(*args)


def decrypt_dir(key_hex: str, src_dir, dst_dir, verify_all: bool = False,
                workers: Optional[int] = None) -> List[DecryptResult]:
    '''解密目录下全部 .db，保持子目录结构；大文件优先调度，避免长尾。'''
    src_dir, dst_dir = Path(src_dir), Path(dst_dir)
    tasks = [(key_hex, p, dst_dir / p.relative_to(src_dir), verify_all) for p in src_dir.rglob('*.db')]
    tasks.sort(key=lambda t: t[1].stat().st_size, reverse=True)
    workers = workers or min(os.cpu_count() or 1, 8)
    if workers <= 1 or len(tasks) <= 1:
        return [_task(t) for t in tasks]
    with ProcessPoolExecutor(max_workers=min(workers, len(tasks))) as pool:
        return list(pool.map(_task, tasks))
