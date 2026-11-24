'''媒体解码与安全取路径：图片 .dat 在内存中解码，文件只允许落在数据目录之内。'''
from __future__ import annotations

import struct
from pathlib import Path
from typing import Optional, Tuple

try:
    from Crypto.Cipher import AES as _AES

    def _ecb_decrypt(key: bytes, data: bytes) -> bytes:
        return _AES.new(key, _AES.MODE_ECB).decrypt(data)
except ImportError:
    from cryptography.hazmat.primitives.ciphers import Cipher, algorithms, modes

    def _ecb_decrypt(key: bytes, data: bytes) -> bytes:
        dec = Cipher(algorithms.AES(key), modes.ECB()).decryptor()
        return dec.update(data) + dec.finalize()

# 格式知识沿用 wxManager/decrypt/decrypt_dat.py
AES_KEYS = {
    b'\x07\x08V1\x08\x07': b'cfcd208495d565ef',
    b'\x07\x08V2\x08\x07': b'43e7d25eb1b9bb64',
}
HEADER_SIZE = 0xF
XOR_TAIL = 0x100000
MAX_MEDIA_BYTES = 64 * 1024 * 1024

_MAGIC = (
    (b'\xff\xd8\xff', 'jpg', 'image/jpeg'),
    (b'\x89PNG\r\n\x1a\n', 'png', 'image/png'),
    (b'GIF87a', 'gif', 'image/gif'),
    (b'GIF89a', 'gif', 'image/gif'),
    (b'BM', 'bmp', 'image/bmp'),
)
_LEGACY_HEADS = ((0xFF, 0xD8), (0x89, 0x50), (0x47, 0x49))


def sniff_image(data: bytes) -> Optional[Tuple[str, str]]:
    '''按文件头识别图片，返回 (扩展名, MIME)；不是图片返回 None。'''
    for magic, ext, mime in _MAGIC:
        if data.startswith(magic):
            return ext, mime
    if data.startswith(b'RIFF') and data[8:12] == b'WEBP':
        return 'webp', 'image/webp'
    return None


def _xor_table(key: int) -> bytes:
    return bytes(b ^ key for b in range(256))


def decode_dat(data: bytes, xor_key: int = 0) -> Optional[bytes]:
    '''解码微信图片 .dat：4.0 为 AES-ECB 头部加尾部异或，旧版为整体单字节异或。失败返回 None。'''
    key = AES_KEYS.get(data[:6])
    if key is not None:
        if len(data) < HEADER_SIZE:
            return None
        enc_len = struct.unpack_from('<H', data, 6)[0]
        n = enc_len // 16 * 16 + 16
        block = data[HEADER_SIZE:HEADER_SIZE + n]
        block += b'\x00' * (-len(block) % 16)
        plain = _ecb_decrypt(key, block)
        pad = plain[-1] if plain else 0
        if not 1 <= pad <= 16:
            return None
        rest = data[HEADER_SIZE + n:]
        return plain[:-pad] + rest[:-XOR_TAIL] + rest[-XOR_TAIL:].translate(_xor_table(xor_key))
    if len(data) >= 2:
        for h0, h1 in _LEGACY_HEADS:
            code = data[0] ^ h0
            if data[1] ^ code == h1:
                return data.translate(_xor_table(code))
    return None


def safe_join(root, rel) -> Optional[Path]:
    '''把相对路径解析到 root 之内；越界（.. 或绝对路径）或非法返回 None。'''
    try:
        base = Path(root).resolve()
        target = (base / rel).resolve()
        target.relative_to(base)
    except (ValueError, OSError):
        return None
    return target


def load_image(path, xor_key: int = 0) -> Optional[Tuple[bytes, str]]:
    '''读取图片文件（.dat 先解码），返回 (字节, MIME)；不存在、过大或不是图片返回 None。'''
    p = Path(path)
    try:
        if not p.is_file() or p.stat().st_size > MAX_MEDIA_BYTES:
            return None
        data = p.read_bytes()
    except OSError:
        return None
    if p.suffix.lower() == '.dat':
        data = decode_dat(data, xor_key)
        if data is None:
            return None
    kind = sniff_image(data[:16]) if data else None
    return (data, kind[1]) if kind else None
