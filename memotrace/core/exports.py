"""将已解析的消息流写为本地下载格式，不依赖旧导出器。"""
from __future__ import annotations

import csv
import html
import json
import unicodedata
from dataclasses import replace
from datetime import datetime
from typing import Iterable, Iterator

from .emojis import strip_builtin_emoji
from .parsers import ParsedMessage

_FORMAT_LABELS = {
    'text': '文本', 'image': '图片', 'audio': '语音', 'video': '视频', 'emoji': '表情',
    'position': '位置', 'file': '文件', 'link': '链接', 'quote': '引用', 'merged': '合并转发',
    'system': '系统', 'pat': '拍一拍', 'transfer': '转账', 'red_envelope': '红包', 'music': '音乐',
    'applet': '小程序', 'wechat_video': '视频号', 'unknown': '未知类型',
}

FORMAT_LABELS = _FORMAT_LABELS  # 对外暴露，供预览面板显示消息类型


def _time_text(timestamp: int) -> str:
    try:
        return datetime.fromtimestamp(timestamp).isoformat(sep=' ', timespec='seconds')
    except (ValueError, OverflowError, OSError):
        return str(timestamp)


def _sender(message: ParsedMessage) -> str:
    return '我' if message.is_sender else (message.sender_name or message.sender or '未知发送者')


def _csv_text(text: str) -> str:
    # 双引号只能保护 CSV 列，不能阻止电子表格把单元格当公式执行。
    for char in text:
        if not char.isspace() and unicodedata.category(char) not in {'Cc', 'Cf'}:
            return "'" + text if char in '=+-@＝＋－＠' else text
    return text


class _Echo:
    def write(self, text: str) -> str:
        return text


def export_csv(messages: Iterable[ParsedMessage]) -> Iterator[str]:
    writer = csv.writer(_Echo(), quoting=csv.QUOTE_ALL)
    # 保留现有离线 CSV 预览器识别的列名，UTF-8 BOM 便于 Excel 直接打开。
    yield chr(0xFEFF) + writer.writerow(('消息ID', '类型', '发送人', '时间', '内容'))
    for message in messages:
        yield writer.writerow((message.server_id or message.local_id,
                               _FORMAT_LABELS.get(message.kind, '未知类型'),
                               _csv_text(_sender(message)), _time_text(message.create_time),
                               _csv_text(message.text)))


_HTML_START = '''<!doctype html>
<html lang="zh-CN">
<head><meta charset="utf-8"><meta name="viewport" content="width=device-width, initial-scale=1">
<meta http-equiv="Content-Security-Policy" content="default-src 'none'; style-src 'unsafe-inline'; base-uri 'none'; form-action 'none'">
<title>留痕 · 离线聊天档案</title>
<style>
:root{color-scheme:light dark;--bg:#f5f7f4;--fg:#1d2b25;--muted:#5d7066;--card:#fff;--own:#d8f0e3;--line:#d5dfd8}
@media(prefers-color-scheme:dark){:root{--bg:#121815;--fg:#e3ece7;--muted:#a1b2a8;--card:#202b25;--own:#1f4636;--line:#2a372f}}
body{margin:0 auto;max-width:48rem;padding:clamp(1rem,4vw,3rem);background:var(--bg);color:var(--fg);font:1rem/1.65 system-ui,sans-serif;overflow-wrap:anywhere}
header{border-bottom:1px solid var(--line);margin-bottom:1.5rem}h1{margin:0}small,header p{color:var(--muted)}
article{margin:.6rem 0;margin-right:auto;width:fit-content;max-width:90%;padding:.55rem .9rem;background:var(--card);border:1px solid var(--line);border-radius:.75rem}
.own{margin-right:0;margin-left:auto;background:var(--own)}article p{margin:.15rem 0;white-space:pre-wrap}
</style></head><body><header>'''


def export_html(messages: Iterable[ParsedMessage], name: str) -> Iterator[str]:
    yield _HTML_START + '<h1>' + html.escape(name) + '</h1><p>离线档案 · 媒体仅保留文字摘要</p></header><main>\n'
    had_messages = False
    for message in messages:
        had_messages = True
        klass = ' class="own"' if message.is_sender else ''
        sender = html.escape(_sender(message))
        stamp = html.escape(_time_text(message.create_time))
        label = _FORMAT_LABELS.get(message.kind, '未知类型')
        text = html.escape(message.text)
        yield f'<article{klass}><small><bdi>{sender}</bdi> · {stamp} · {label}</small><p dir="auto">{text}</p></article>\n'
    if not had_messages:
        yield '<p>所选范围没有消息。</p>\n'
    yield '</main></body></html>\n'


def _example(messages: list[ParsedMessage]) -> dict | None:
    first = next((i for i, m in enumerate(messages) if not m.is_sender), len(messages))
    last = next((i for i in range(len(messages) - 1, first, -1) if messages[i].is_sender), first)
    if last == first:
        return None
    turns = []
    role = None
    texts = []
    for message in messages[first:last + 1]:
        new_role = 'assistant' if message.is_sender else 'user'
        if new_role != role:
            if texts:
                turns.append({'role': role, 'content': '\n'.join(texts)})
            role, texts = new_role, []
        texts.append(message.text)
    turns.append({'role': role, 'content': '\n'.join(texts)})
    return {'conversations': turns}


def iter_training_examples(messages: Iterable[ParsedMessage]) -> Iterator[dict]:
    """按 ChatGLM3 约定切分出问答样本：仅私聊文字，按间隔切段，每段最多 64 条。

    表情不进入训练数据：整条消息的表情（kind='emoji'）直接丢弃；文字消息里内嵌的
    内置表情占位符（如 [旺柴]）会被剥离，纯表情消息剥离后为空也会丢弃。
    """
    pending: list[ParsedMessage] = []
    for message in messages:
        if message.kind != 'text' or not message.text.strip():
            continue
        text = strip_builtin_emoji(message.text)
        if not text.strip():
            continue
        if text != message.text:
            message = replace(message, text=text)
        if pending and (len(pending) >= 64 or message.create_time - pending[-1].create_time > 120):
            example = _example(pending)
            if example is not None:
                yield example
            pending.clear()
        pending.append(message)
    example = _example(pending)
    if example is not None:
        yield example


def dump_examples_json(examples: Iterable[dict]) -> Iterator[str]:
    """ChatGLM3 风格的 JSON 数组，样本已切分好。"""
    yield '[\n'
    separator = ''
    for example in examples:
        yield separator + json.dumps(example, ensure_ascii=False)
        separator = ',\n'
    yield '\n]\n'


def export_training_json(messages: Iterable[ParsedMessage]) -> Iterator[str]:
    """ChatGLM3 风格的 JSON 数组。"""
    return dump_examples_json(iter_training_examples(messages))


def split_train_dev(examples: list[dict], dev_ratio: float = 0.1) -> tuple[list[dict], list[dict]]:
    """切分训练集与验证集。ChatGLM3 要求两者都存在，样本太少时两边同源。"""
    total = len(examples)
    if total <= 1:
        return list(examples), list(examples)
    dev_count = min(max(1, round(total * dev_ratio)), total - 1)
    cut = total - dev_count
    return examples[:cut], examples[cut:]


def export_training_jsonl(examples: Iterable[dict]) -> Iterator[str]:
    """ChatGLM3 官方 AdvertiseGen 风格：每行一个样本的 JSON Lines。"""
    for example in examples:
        yield json.dumps(example, ensure_ascii=False) + '\n'
