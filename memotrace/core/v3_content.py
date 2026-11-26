"""隔离微信 3.x 的 LZ4 正文与 BytesExtra 格式，不加载旧版 wxManager。"""
from __future__ import annotations

from functools import lru_cache

try:
    from lz4 import block as lz4_block
except ImportError:
    lz4_block = None

MAX_XML_SIZE = 8 * 1024 * 1024
MAX_EXTRA_SIZE = 256 * 1024


def _xml_bytes(text: str) -> bytes | None:
    text = text.strip(chr(0xFEFF) + '\x00 \t\r\n')
    if not text.startswith('<') or not text.endswith('>') or len(text) > MAX_XML_SIZE:
        return None
    # 旧客户端有时写出 XML 1.0 不允许的控制字符或对应实体。
    return text.replace('\x00', '').replace('\x01', '').replace('&#x01;', '').encode('utf-8')


def decode_v3_xml(value: bytes | str | None) -> bytes | None:
    """接受微信的裸 LZ4 块、带长度的 LZ4 块和已经解压的 XML。"""
    if not isinstance(value, (bytes, str)) or not value or len(value) > MAX_XML_SIZE:
        return None
    if isinstance(value, str):
        return _xml_bytes(value)
    if value.lstrip(b'\xef\xbb\xbf\x00 \t\r\n').startswith(b'<'):
        decoded = _xml_bytes(value.decode('utf-8', errors='replace'))
        if decoded:
            return decoded
    if lz4_block is None:
        return None
    # WeChat 的裸块没有长度头。LZ4 的重复段每个延长字节最多扩展 255 字节。
    # 给供应的解码缓冲设上限，不让损坏的消息拖垮整个会话。
    sizes = [min(MAX_XML_SIZE, len(value) * 255 + 16)]
    if len(value) > 4 and 0 < int.from_bytes(value[:4], 'little') <= MAX_XML_SIZE:
        sizes.append(-1)  # 由 lz4 读取已校验的长度头
    for size in sizes:
        try:
            content = lz4_block.decompress(value, uncompressed_size=size)
        except (lz4_block.LZ4BlockError, ValueError):
            continue
        decoded = _xml_bytes(content.decode('utf-8', errors='replace'))
        if decoded:
            return decoded
    return None


@lru_cache(maxsize=1)
def _extra_message_class():
    from google.protobuf import descriptor_pb2, descriptor_pool, message_factory

    # 沿用 wxManager/parser/util/protocbuf/msg.proto 的字段号，只保留发送者所需字段。
    schema = descriptor_pb2.FileDescriptorProto(name='memotrace_v3_extra.proto', syntax='proto3')
    item = schema.message_type.add(name='ExtraItem')
    item.field.add(name='kind', number=1, type=5, label=1)  # int32
    item.field.add(name='value', number=2, type=9, label=1)  # string
    message = schema.message_type.add(name='MessageBytesExtra')
    message.field.add(name='items', number=3, type=11, label=3, type_name='.ExtraItem')
    descriptor = descriptor_pool.DescriptorPool().Add(schema).message_types_by_name['MessageBytesExtra']
    return message_factory.GetMessageClass(descriptor)


def extra_items(extra: bytes | None):
    if not isinstance(extra, bytes) or not extra or len(extra) > MAX_EXTRA_SIZE:
        return ()
    from google.protobuf.message import DecodeError

    try:
        return _extra_message_class().FromString(extra).items
    except DecodeError:
        return ()


def image_paths(extra: bytes | None) -> list[str]:
    paths = []
    for item in sorted(extra_items(extra), key=lambda item: -item.kind):
        if item.kind not in (3, 4):
            continue
        parts = item.value.replace('\\', '/').split('/')
        if len(parts) > 1 and parts[0].lower() != 'filestorage':
            parts = parts[1:]
        if (len(parts) >= 3 and parts[0].lower() == 'filestorage' and parts[1].lower() == 'msgattach'
                and all(part and part not in ('.', '..') and ':' not in part for part in parts)):
            paths.append('/'.join(parts))
    return paths


def group_sender(extra: bytes | None) -> str:
    for item in reversed(extra_items(extra)):
        if item.kind != 1:
            continue  # 其他条目是媒体路径等元数据，不是发送者
        sender = item.value.partition(':')[0].strip()
        if sender and len(sender) <= 128 and all(c.isalnum() or c in '_-@.' for c in sender):
            return sender
    return ''
