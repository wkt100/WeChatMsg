'''解析层：按消息类型注册的纯函数，输入 RawMessage 和 ContactBook，不做任何 IO。'''
from __future__ import annotations

import xml.etree.ElementTree as ET
from dataclasses import dataclass, field
from typing import Callable, Dict, Optional

from .contacts import ContactBook
from .models import MsgType, RawMessage


@dataclass(frozen=True, slots=True)
class ParsedMessage:
    local_id: int
    server_id: int
    sort_seq: int
    create_time: int
    talker: str
    sender: str
    sender_name: str
    is_sender: bool
    kind: str  # text / image / audio / link / quote / unknown ...
    text: str  # 一行摘要，用于列表和搜索
    data: dict = field(default_factory=dict)  # 该类型的结构化字段


def parse_xml(text: str) -> Optional[ET.Element]:
    '''解析聊天里的 XML。内容不可信：拒绝 DOCTYPE 和 ENTITY，格式错误返回 None。'''
    if not text:
        return None
    start = text.find('<')
    if start < 0:
        return None
    text = text[start:]
    lowered = text.lower()
    if '<!doctype' in lowered or '<!entity' in lowered:
        return None
    try:
        return ET.fromstring(text)
    except ET.ParseError:
        return None


def strip_sender_prefix(raw: RawMessage) -> str:
    '''群聊里收到的消息正文可能带有 wxid + 冒号 + 换行 的前缀，统一去掉。'''
    prefix = raw.sender + ':\n'
    if raw.talker.endswith('@chatroom') and not raw.is_sender and raw.sender and raw.content.startswith(prefix):
        return raw.content[len(prefix):]
    return raw.content


def _int(value) -> Optional[int]:
    try:
        return int(value)
    except (TypeError, ValueError):
        return None


def _float(value) -> Optional[float]:
    try:
        return float(value)
    except (TypeError, ValueError):
        return None


def _child_text(el, path: str) -> str:
    node = el.find(path) if el is not None else None
    return (node.text or '').strip() if node is not None else ''


def _appmsg(raw: RawMessage):
    root = parse_xml(raw.xml)
    return root.find('appmsg') if root is not None else None


_HANDLERS: Dict[int, Callable] = {}


def register(*types):
    def deco(fn):
        for t in types:
            _HANDLERS[t] = fn
        return fn
    return deco


@register(MsgType.TEXT)
def _text(raw, body):
    return 'text', body, {}


@register(2)
def _app_text(raw, body):
    return 'text', _child_text(_appmsg(raw), 'title') or body, {}


@register(MsgType.SYSTEM, MsgType.PAT)
def _system(raw, body):
    root = parse_xml(body)
    text = ''.join(root.itertext()).strip() if root is not None else body
    return ('pat' if raw.local_type == MsgType.PAT else 'system'), text, {}


@register(MsgType.IMAGE)
def _image(raw, body):
    root = parse_xml(body)
    img = root.find('img') if root is not None else None
    md5 = (img.get('md5') or '').lower() if img is not None else ''
    ok = len(md5) == 32 and all(c in '0123456789abcdef' for c in md5)
    return 'image', '[图片]', {'md5': md5} if ok else {}


def _valid_md5(value) -> str:
    value = (value or '').lower()
    return value if len(value) == 32 and all(c in '0123456789abcdef' for c in value) else ''


@register(MsgType.VIDEO)
def _video(raw, body):
    root = parse_xml(body)
    v = root.find('videomsg') if root is not None else None
    data = {}
    if v is not None:
        md5 = _valid_md5(v.get('md5'))
        if md5:
            data['md5'] = md5
        secs = _int(v.get('playlength'))
        if secs is not None:
            data['duration_s'] = secs
    return 'video', '[视频]', data


@register(MsgType.AUDIO)
def _audio(raw, body):
    root = parse_xml(body)
    voice = root.find('voicemsg') if root is not None else None
    ms = _int(voice.get('voicelength')) if voice is not None else None
    return 'audio', '[语音]', {'duration_ms': ms}


@register(MsgType.EMOJI)
def _emoji(raw, body):
    root = parse_xml(body)
    emoji = root.find('emoji') if root is not None else None
    data = {}
    if emoji is not None:
        md5 = _valid_md5(emoji.get('md5'))
        if md5:
            data['md5'] = md5
        url = emoji.get('cdnurl') or ''
        if url.startswith(('http://', 'https://')):
            data['url'] = url
    return 'emoji', '[表情]', data


@register(MsgType.POSITION)
def _position(raw, body):
    root = parse_xml(body)
    loc = root.find('location') if root is not None else None
    if loc is None:
        return 'position', '[位置]', {}
    data = {'lat': _float(loc.get('x')), 'lng': _float(loc.get('y')),
            'poi': loc.get('poiname') or '', 'label': loc.get('label') or ''}
    text = ' '.join(p for p in ('[位置]', data['poi'], data['label']) if p)
    return 'position', text, data


_LINK_KINDS = {
    MsgType.LINK: ('link', '[链接]'),
    MsgType.MUSIC: ('music', '[音乐]'),
    MsgType.APPLET: ('applet', '[小程序]'),
    MsgType.WECHAT_VIDEO: ('wechat_video', '[视频号]'),
}


@register(*_LINK_KINDS)
def _link(raw, body):
    app = _appmsg(raw)
    kind, label = _LINK_KINDS[raw.local_type]
    data = {'title': _child_text(app, 'title'), 'desc': _child_text(app, 'des'), 'url': _child_text(app, 'url')}
    return kind, (label + ' ' + data['title']).strip(), data


@register(MsgType.FILE)
def _file(raw, body):
    app = _appmsg(raw)
    data = {'name': _child_text(app, 'title'), 'size': _int(_child_text(app, 'appattach/totallen'))}
    md5 = _child_text(app, 'md5').lower() or _child_text(app, 'appattach/md5').lower()
    ext = _child_text(app, 'appattach/fileext')
    if len(md5) == 32 and all(c in '0123456789abcdef' for c in md5):
        data['md5'] = md5
    if 1 <= len(ext) <= 8 and ext.isalnum() and ext.isascii():
        data['ext'] = ext.lower()
    return 'file', ('[文件] ' + data['name']).strip(), data


@register(MsgType.QUOTE)
def _quote(raw, body):
    app = _appmsg(raw)
    title = _child_text(app, 'title')
    refer = app.find('refermsg') if app is not None else None
    data = {
        'server_id': _int(_child_text(refer, 'svrid')),
        'sender': _child_text(refer, 'displayname'),
        'content': _child_text(refer, 'content'),
    }
    return 'quote', title, data


@register(MsgType.MERGED)
def _merged(raw, body):
    title = _child_text(_appmsg(raw), 'title')
    return 'merged', ('[聊天记录] ' + title).strip(), {'title': title}


@register(MsgType.TRANSFER)
def _transfer(raw, body):
    desc = _child_text(_appmsg(raw), 'wcpayinfo/feedesc')
    return 'transfer', ('[转账] ' + desc).strip(), {'amount': desc}


@register(MsgType.RED_ENVELOPE)
def _red_envelope(raw, body):
    return 'red_envelope', '[红包]', {}


def parse_message(raw: RawMessage, book: ContactBook) -> ParsedMessage:
    body = strip_sender_prefix(raw) or raw.xml  # 正文为空时回退到压缩内容里的 XML
    handler = _HANDLERS.get(raw.local_type)
    unknown = ('unknown', '[消息类型 %d]' % raw.local_type, {})
    try:
        kind, text, data = handler(raw, body) if handler else unknown
    except Exception:
        kind, text, data = unknown
    return ParsedMessage(
        local_id=raw.local_id, server_id=raw.server_id, sort_seq=raw.sort_seq,
        create_time=raw.create_time, talker=raw.talker, sender=raw.sender,
        sender_name=book.display_name(raw.sender) if raw.sender else '',
        is_sender=raw.is_sender, kind=kind, text=text, data=data,
    )
