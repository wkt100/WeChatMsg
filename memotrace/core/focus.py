"""单人关注模式：对指定联系人的消息做增量同步与 AI 训练 JSON 导出。

工作区布局：
  workspace/config.json     关注配置（启动器与 CLI 共用）
  workspace/state.json      水位线与分片指纹，重启续传
  workspace/messages.jsonl  追加式已解析消息
  workspace/db/             解密后的工作副本（只含消息与联系人库）
  workspace/训练数据.json    导出的 ChatGLM3 风格训练数据
  workspace/train.json       ChatGLM3 微调训练集（data_config.train_file）
  workspace/dev.json         ChatGLM3 微调验证集（data_config.val_file）
"""
from __future__ import annotations

import json
import os
from dataclasses import asdict, dataclass
from pathlib import Path
from time import sleep, time

from .db import find_shards
from .exports import (dump_examples_json, export_html, export_training_json, iter_training_examples,
                      split_train_dev)
from .import_account import _decrypt_one, database_root, detect_account
from .v3_wal import WalError, merge_v3_wal
from .parsers import ParsedMessage
from .store import ChatStore
from .v3 import find_v3_shards

KIND_LABELS = {'private': '好友私聊', 'group': '群聊全部发言', 'group_member': '群内指定成员'}


class SyncError(Exception):
    pass


@dataclass(frozen=True)
class FocusConfig:
    kind: str = 'private'
    conversation: str = ''  # 好友 wxid 或群聊 wxid
    member: str = ''  # 群内成员 wxid，仅 group_member 模式使用
    raw_dir: str = ''
    workspace: str = ''
    version: int = 4
    interval: int = 30
    backfill: bool = True  # 首次同步是否回溯全部历史
    auto_export: bool = True  # 每次有新消息后自动更新训练 JSON
    me: str = ''  # 本人 wxid，用于核对登录账号

    def validate(self) -> None:
        if self.kind not in KIND_LABELS:
            raise SyncError('关注类型无效。')
        if not self.conversation.strip():
            raise SyncError('请填写要关注的会话 wxid。')
        if self.kind == 'group_member':
            if not self.conversation.strip().endswith('@chatroom'):
                raise SyncError('群内成员模式的会话需要是群聊 wxid（以 @chatroom 结尾）。')
            if not self.member.strip():
                raise SyncError('群内成员模式需要填写成员 wxid。')
        if not self.raw_dir.strip():
            raise SyncError('请设置原始微信目录。')
        if not self.workspace.strip():
            raise SyncError('请设置数据保存目录。')
        if self.version not in (3, 4):
            raise SyncError('微信版本只支持 3 或 4。')
        if self.interval < 5:
            raise SyncError('同步间隔不能小于 5 秒。')


def load_json(path) -> dict:
    try:
        return json.loads(Path(path).read_text(encoding='utf-8'))
    except (FileNotFoundError, ValueError):
        return {}


def save_json(path, data: dict) -> None:
    path = Path(path)
    tmp = path.with_name(path.name + '.partial')
    tmp.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding='utf-8')
    os.replace(tmp, path)


def save_config(config: FocusConfig) -> None:
    workspace = Path(config.workspace).expanduser()
    workspace.mkdir(parents=True, exist_ok=True)
    save_json(workspace / 'config.json', asdict(config))


def load_config(workspace) -> FocusConfig | None:
    data = load_json(Path(workspace) / 'config.json')
    if not data.get('conversation'):
        return None
    try:
        return FocusConfig(**data)
    except TypeError:
        return None


def _fingerprint(path: Path, version: int = 4):
    '''分片指纹：主库大小与修改时间，微信 3.x 还要带上同名 -wal 文件。

    3.x 的新消息先写进 WAL，主库要等 checkpoint 才回写，
    只看主库会永远判定"没有变化"，导致漏掉新消息。
    '''
    def stamp(candidate):
        try:
            stat = candidate.stat()
        except OSError:
            return [-1, -1]
        return [stat.st_size, stat.st_mtime_ns]

    states = stamp(path)
    if version == 3:
        states = states + stamp(path.with_name(path.name + '-wal'))
    return states


def _readable(target: Path, version: int) -> bool:
    '''校验解密结果能否被 SQLite 正常读取，避免把写坏的副本当成有效数据。'''
    from .db import open_readonly
    conn = open_readonly(target)
    try:
        conn.execute('SELECT count(*) FROM sqlite_master').fetchone()
        if version == 3:
            tables = {row[0] for row in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")}
            if 'MSG' in tables:
                conn.execute('SELECT count(*) FROM MSG').fetchone()
        return True
    except Exception:
        return False
    finally:
        conn.close()


def _snapshot(source: Path):
    '''主库与 WAL 的状态，用于判断解密期间源库是否被改写。'''
    states = []
    for path in (source, source.with_name(source.name + '-wal')):
        try:
            stat = path.stat()
            states.append((stat.st_ino, stat.st_size, stat.st_mtime_ns))
        except OSError:
            states.append(None)
    return states


def _decrypt_shard(key: str, source: Path, target: Path, version: int) -> bool:
    '''把一个分片解密到 target。微信 3.x 需要在解密后合并 WAL，否则看不到新消息。'''
    if version != 3:
        return _decrypt_one(key, source, target, version)
    from wxManager.decrypt.decrypt_v3 import decrypt_db_file_v3
    detail = ''
    for _ in range(3):
        before = _snapshot(source)
        success, detail = decrypt_db_file_v3(key, str(source), str(target))
        if not success:
            time.sleep(0.5)
            continue
        try:
            merge_v3_wal(source, target, key)
        except WalError as error:
            detail = str(error)
            time.sleep(0.5)
            continue
        if _snapshot(source) != before:
            # 微信正在写入，解密结果可能不完整，重来一次
            detail = '源数据库正在变化'
            time.sleep(0.5)
            continue
        if not _readable(target, version):
            detail = '解密结果校验失败'
            time.sleep(0.5)
            continue
        return True
    raise SyncError(f'解密 {source.name} 失败：{detail}')


def _pending_inputs(inputs, fingerprints, version: int):
    '''挑出指纹变化、需要重新解密的分片。'''
    pending = []
    for path, relative, required in inputs:
        if not path.is_file():
            if required:
                raise SyncError(f'原始目录缺少 {path.name}。')
            continue
        fp = _fingerprint(path, version)
        if fingerprints.get(str(relative)) != fp:
            pending.append((path, relative, fp))
    return pending


def _focus_inputs(source: Path, version: int):
    '''单人同步只需要消息库与联系人库，不必复制语音、表情等媒体库。'''
    if version == 3:
        candidates = {}
        multi = source / 'Multi'
        if multi.is_dir():
            candidates.update({path.name: path for path in find_v3_shards(multi)})
        candidates.update({path.name: path for path in find_v3_shards(source)})
        if not candidates or not (source / 'MicroMsg.db').is_file():
            raise SyncError('微信 3.x 目录需要 MicroMsg.db 和 MSG数字.db。')
        return [(source / 'MicroMsg.db', Path('MicroMsg.db'), True),
                *((path, Path(name), True) for name, path in sorted(candidates.items()))]
    message_dir = source / 'message'
    shards = find_shards(message_dir, 'message') if message_dir.is_dir() else []
    if not shards:
        raise SyncError('微信 4.x 目录需要 message/message_数字.db。')
    inputs = [(path, Path('message') / path.name, True) for path in shards]
    contact = source / 'contact' / 'contact.db'
    if contact.is_file():
        inputs.append((contact, Path('contact') / 'contact.db', False))
    return inputs


def _collect(config: FocusConfig, db_root: Path, me: str, watermark: int):
    '''从水位线之后读取目标会话的新消息；群成员模式只保留该成员的发言。'''
    lines = []
    with ChatStore(db_root, me, config.version) as store:
        while True:
            page = store.history_after(config.conversation, watermark, 500)
            if not page.messages:
                break
            for message in page.messages:
                if config.kind == 'group_member' and message.sender != config.member:
                    continue
                lines.append(json.dumps(_line(message), ensure_ascii=False))
            watermark = page.messages[-1].sort_seq
            if page.next_cursor is None:
                break
    return lines, watermark


def _line(message: ParsedMessage) -> dict:
    return {'local_id': message.local_id, 'server_id': message.server_id, 'sort_seq': message.sort_seq,
            'create_time': message.create_time, 'talker': message.talker, 'sender': message.sender,
            'sender_name': message.sender_name, 'is_sender': message.is_sender,
            'kind': message.kind, 'text': message.text}


def _restore(obj: dict) -> ParsedMessage:
    return ParsedMessage(local_id=int(obj.get('local_id', 0)), server_id=int(obj.get('server_id', 0)),
                         sort_seq=int(obj.get('sort_seq', 0)), create_time=int(obj.get('create_time', 0)),
                         talker=obj.get('talker', ''), sender=obj.get('sender', ''),
                         sender_name=obj.get('sender_name', ''), is_sender=bool(obj.get('is_sender')),
                         kind=obj.get('kind', 'text'), text=obj.get('text', ''), data={})


def sync_once(config: FocusConfig, *, key: str, me: str, decrypt=None, report=None) -> tuple[int, int]:
    '''执行一轮增量同步：解密有变化的消息库，按水位线追加新消息。返回 (新增条数, 累计条数)。'''
    decrypt = decrypt or _decrypt_shard
    report = report or (lambda text: None)
    source = database_root(Path(config.raw_dir).expanduser(), config.version)
    workspace = Path(config.workspace).expanduser()
    workspace.mkdir(parents=True, exist_ok=True)
    state = load_json(workspace / 'state.json')
    target = [config.kind, config.conversation, config.member]
    if state.get('target', target) != target:
        raise SyncError('该保存目录已用于其他关注目标，请更换一个空目录。')
    fingerprints = state.get('fingerprints', {})
    db_root = workspace / 'db'
    inputs = _focus_inputs(source, config.version)
    pending = _pending_inputs(inputs, fingerprints, config.version)
    if pending:
        report(f'正在解密 {len(pending)} 个数据库（首次同步较慢，请稍候）…')
    for index, (path, relative, fp) in enumerate(pending, 1):
        report(f'正在解密 {relative}（{index}/{len(pending)}）…')
        destination = db_root / relative
        destination.parent.mkdir(parents=True, exist_ok=True)
        staging = destination.with_name(destination.name + '.partial')
        try:
            if not decrypt(key, path, staging, config.version):
                raise SyncError(f'解密 {relative} 失败，请确认对应微信账号已登录。')
            os.replace(staging, destination)
        finally:
            staging.unlink(missing_ok=True)
        fingerprints[str(relative)] = fp
    watermark = int(state.get('watermark', -1))
    if not state.get('started') and not config.backfill:
        # 不回溯历史：直接定位到当前最新位置，只同步之后的新消息
        with ChatStore(db_root, me, config.version) as store:
            watermark = store.shards.seek_time(config.conversation, 2 ** 62) or -1
    lines, watermark = _collect(config, db_root, me, watermark)
    if lines:
        with open(workspace / 'messages.jsonl', 'a', encoding='utf-8') as stream:
            stream.write('\n'.join(lines) + '\n')
    state.update({'target': target, 'me': me, 'watermark': watermark, 'started': True,
                  'fingerprints': fingerprints, 'messages': int(state.get('messages', 0)) + len(lines),
                  'last_sync': time()})
    save_json(workspace / 'state.json', state)
    return len(lines), state['messages']


def workspace_messages(workspace):
    '''按时间顺序读出工作区已积累的消息，按 (sort_seq, local_id) 去重。'''
    workspace = Path(workspace)
    seen = set()
    try:
        text = (workspace / 'messages.jsonl').read_text(encoding='utf-8')
    except FileNotFoundError:
        return
    for line in text.splitlines():
        line = line.strip()
        if not line:
            continue
        try:
            obj = json.loads(line)
        except ValueError:
            continue
        key = (obj.get('sort_seq', 0), obj.get('local_id', 0))
        if key in seen:
            continue
        seen.add(key)
        yield _restore(obj)


def export_training_json_file(workspace) -> int:
    '''把工作区积累的消息导出为 ChatGLM3 风格训练 JSON，返回消息条数。'''
    workspace = Path(workspace)
    workspace.mkdir(parents=True, exist_ok=True)
    count = sum(1 for _ in workspace_messages(workspace))
    with open(workspace / '训练数据.json', 'w', encoding='utf-8') as stream:
        for chunk in export_training_json(workspace_messages(workspace)):
            stream.write(chunk)
    return count


def recent_messages(workspace, limit: int = 50) -> list[ParsedMessage]:
    '''读出工作区最近的消息（按时间正序），用于控制台预览。

    只读取文件尾部，避免长时间同步后整个 jsonl 被反复读进内存。
    '''
    path = Path(workspace) / 'messages.jsonl'
    try:
        size = path.stat().st_size
        with open(path, 'rb') as stream:
            stream.seek(max(0, size - 512 * 1024))  # 尾部 512 KB 足够放下最近的消息
            data = stream.read()
    except OSError:
        return []
    text = data.decode('utf-8', errors='ignore')
    lines = text.splitlines()
    if size > 512 * 1024:
        lines = lines[1:]  # 丢弃可能被截断的第一行
    seen = set()
    recent = []
    for line in reversed(lines):
        line = line.strip()
        if not line:
            continue
        try:
            obj = json.loads(line)
        except ValueError:
            continue
        key = (obj.get('sort_seq', 0), obj.get('local_id', 0))
        if key in seen:
            continue
        seen.add(key)
        recent.append(_restore(obj))
        if len(recent) >= limit:
            break
    recent.reverse()
    return recent


def export_training_dataset_files(workspace) -> tuple[Path, Path]:
    """导出 ChatGLM3 微调所需的 train.json 与 dev.json，返回两个文件路径。

    ChatGLM3 的 finetune_hf.py 要求同时提供训练集与验证集，否则 do_eval 会被关闭。
    """
    workspace = Path(workspace)
    workspace.mkdir(parents=True, exist_ok=True)
    examples = list(iter_training_examples(workspace_messages(workspace)))
    train, dev = split_train_dev(examples)
    train_path = workspace / 'train.json'
    dev_path = workspace / 'dev.json'
    with open(train_path, 'w', encoding='utf-8') as stream:
        for chunk in dump_examples_json(train):
            stream.write(chunk)
    with open(dev_path, 'w', encoding='utf-8') as stream:
        for chunk in dump_examples_json(dev):
            stream.write(chunk)
    return train_path, dev_path


def export_html_file(workspace, name='单人同步') -> Path:
    '''把工作区积累的消息导出为可直接浏览的 HTML，返回文件路径。'''
    workspace = Path(workspace)
    workspace.mkdir(parents=True, exist_ok=True)
    target = workspace / '消息查看.html'
    with open(target, 'w', encoding='utf-8') as stream:
        for chunk in export_html(workspace_messages(workspace), name):
            stream.write(chunk)
    return target


def _detect(config: FocusConfig):
    return detect_account(database_root(Path(config.raw_dir).expanduser(), config.version), config.version)


def run_loop(config: FocusConfig, stop, report, *, decrypt=None, detect=None) -> None:
    '''准实时同步循环：每 interval 秒一轮，直到 stop 置位。report 接收状态文本。'''
    config.validate()
    workspace = Path(config.workspace).expanduser()
    workspace.mkdir(parents=True, exist_ok=True)
    save_config(config)
    log_path = workspace / 'sync.log'

    def say(text: str) -> None:
        try:
            from datetime import datetime
            with open(log_path, 'a', encoding='utf-8') as stream:
                stream.write(f'{datetime.now():%m-%d %H:%M:%S} {text}\n')
        except OSError:
            pass
        report(text)

    key = me = ''
    while not stop.is_set():
        started = time()
        try:
            if not key:
                say('正在检测微信登录账号…')
                detected, key = (detect or _detect)(config)
                if config.me and detected != config.me:
                    raise SyncError(f'当前登录账号 {detected} 与本人 wxid {config.me} 不一致')
                me = detected
                say(f'已识别登录账号 {me}，开始增量同步…')
            count, total = sync_once(config, key=key, me=me, decrypt=decrypt, report=say)
            note = f'新增 {count} 条，累计 {total} 条'
            if count and config.auto_export:
                say('正在更新训练 JSON…')
                export_training_json_file(workspace)
                export_training_dataset_files(workspace)
                note += '，训练 JSON 已更新'
            say(f'单人同步完成：{note}。')
        except Exception as error:
            key = ''  # 下轮重新检测账号，覆盖重新登录、切换账号等情况
            say(f'单人同步失败：{error}，稍后自动重试。')
        stop.wait(max(1.0, config.interval - (time() - started)))
