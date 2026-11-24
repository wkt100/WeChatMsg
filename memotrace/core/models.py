'''统一消息模型：把数据库行归一化为 RawMessage，解析阶段只处理它，不再做 IO。'''
from __future__ import annotations

import threading
from dataclasses import dataclass
from typing import Optional

try:
    import zstandard
except ImportError:  # 没装 zstandard 时，只有压缩内容无法解码
    zstandard = None

ZSTD_MAGIC = b'\x28\xb5\x2f\xfd'


class MsgType:
    '''消息类型常量，取值沿用 wxManager/model/message.py 的 MessageType。'''
    TEXT = 1
    IMAGE = 3
    AUDIO = 34
    BUSINESS_CARD = 42
    VIDEO = 43
    EMOJI = 47
    POSITION = 48
    VOIP = 50
    SYSTEM = 10000
    FILE = 25769803825
    LINK = 21474836529
    MUSIC = 12884901937
    QUOTE = 244813135921
    MERGED = 81604378673
    APPLET = 141733920817
    WECHAT_VIDEO = 219043332145
    PAT = 266287972401
    RED_ENVELOPE = 8594229559345
    TRANSFER = 8589934592049


_local = threading.local()


def _decompressor():
    '''每个线程复用一个解压器，避免逐条消息重复创建。'''
    dctx = getattr(_local, 'dctx', None)
    if dctx is None:
        dctx = _local.dctx = zstandard.ZstdDecompressor()
    return dctx


def decode_blob(data) -> str:
    '''把数据库里的文本或 BLOB 解码成 str；zstd 压缩的先解压，坏字节用替换符而不是抛异常。'''
    if data is None:
        return ''
    if isinstance(data, str):
        return data
    data = bytes(data)
    if data.startswith(ZSTD_MAGIC):
        if zstandard is None:
            raise RuntimeError('需要安装 zstandard 才能解压消息内容')
        data = _decompressor().decompress(data)
    return data.decode('utf-8', errors='replace')


@dataclass(frozen=True, slots=True)
class RawMessage:
    local_id: int
    server_id: int
    sort_seq: int
    local_type: int
    talker: str  # 会话对象（好友或群聊的 wxid）
    sender: str  # 发送者 wxid
    is_sender: bool  # 是否为自己发送
    create_time: int  # 秒级时间戳
    status: int
    content: str  # message_content 解码后的文本
    compress_content: Optional[bytes] = None  # 原始 BLOB，需要时再解码
    packed_info: Optional[bytes] = None

    @classmethod
    def from_row(cls, row, talker: str, me: str) -> 'RawMessage':
        sender = row['sender_username'] or ''
        compress = row['compress_content']
        packed = row['packed_info_data']
        return cls(
            local_id=row['local_id'],
            server_id=row['server_id'],
            sort_seq=row['sort_seq'],
            local_type=row['local_type'],
            talker=talker,
            sender=sender,
            is_sender=(sender == me),
            create_time=row['create_time'],
            status=row['status'],
            content=decode_blob(row['message_content']),
            compress_content=bytes(compress) if compress else None,
            packed_info=bytes(packed) if packed else None,
        )

    @property
    def xml(self) -> str:
        '''应用类消息的 XML：优先取 compress_content，没有再退回 content。'''
        if self.compress_content:
            return decode_blob(self.compress_content)
        return self.content
