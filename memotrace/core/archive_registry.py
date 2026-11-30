"""Local archive registry and opt-in snapshot policy."""
from __future__ import annotations

import json
import os
from dataclasses import asdict, dataclass, replace
from datetime import datetime
from pathlib import Path
from tempfile import NamedTemporaryFile
from time import time
from uuid import NAMESPACE_URL, uuid4, uuid5

from .import_account import database_root, import_account

DAY = 24 * 60 * 60
RETRY = 15 * 60
# 启动器与命令行共用的档案清单位置
REGISTRY_PATH = Path(os.getenv('LOCALAPPDATA') or Path.home()) / 'MemoTrace' / 'launcher.json'


@dataclass(frozen=True)
class Archive:
    archive: str
    me: str
    version: int
    source: str = ''
    media: str = ''
    name: str = ''
    backup_dir: str = ''
    automatic: bool = False
    last_backup: float = 0
    configured_at: float = 0
    previous_archives: tuple[str, ...] = ()
    focus_config: str = ''  # 单人同步配置（JSON），由启动器读写

    @property
    def label(self):
        return self.name or self.me


def find_archives(folder: Path) -> list[tuple[Path, int]]:
    """Recognize a plaintext archive or search up to three child levels."""
    from .db import find_shards
    from .decrypt import SQLITE_HEADER
    from .v3 import find_v3_shards

    def plaintext(path):
        try:
            if not path.is_file():
                return False
            with path.open('rb') as stream:
                return stream.read(len(SQLITE_HEADER)) == SQLITE_HEADER
        except OSError:
            return False

    def scan(path, depth):
        if plaintext(path / 'MicroMsg.db') and any(plaintext(shard) for shard in find_v3_shards(path)):
            return [(path, 3)]
        messages = path / 'message'
        if (plaintext(path / 'session/session.db') and messages.is_dir()
                and any(plaintext(shard) for shard in find_shards(messages, 'message'))):
            return [(path, 4)]
        if depth == 0:
            return []
        results = []
        for child in sorted(path.iterdir()):
            try:
                if (not child.name.startswith('.') and child.is_dir()
                        and not child.is_symlink() and not getattr(child, 'is_junction', lambda: False)()):
                    results.extend(scan(child, depth - 1))
            except OSError:
                continue
        return results

    return scan(folder.resolve(), 3)


def snapshot_id(identifier: str, path) -> str:
    """快照的稳定路由标识，启动器、网页与命令行共用同一算法。"""
    return 'snapshot-' + uuid5(NAMESPACE_URL, f'{identifier}/{path}').hex


def snapshot_map(profiles: dict[str, Archive]) -> dict[str, Archive]:
    """收集所有档案的历史快照，供 hub 按快照标识直接打开。"""
    result: dict[str, Archive] = {}
    for identifier, profile in profiles.items():
        try:
            snapshots = list_snapshots(profile, identifier)
        except (OSError, ValueError):
            continue
        for path, _ in snapshots[1:]:  # index 0 是最新档案本身，由档案标识直接服务
            result[snapshot_id(identifier, path)] = replace(profile, archive=str(path))
    return result


def list_snapshots(profile: Archive, identifier: str) -> list[tuple[Path, datetime | None]]:
    current = Path(profile.archive).resolve()
    paths = {Path(path).resolve() for path in profile.previous_archives}
    if profile.backup_dir and len(identifier) == 32 and all(c in '0123456789abcdef' for c in identifier):
        folder = Path(profile.backup_dir) / ('留痕-' + identifier)
        if folder.is_dir():
            paths.update(path for path, version in find_archives(folder) if version == profile.version)
    paths.discard(current)

    def timestamp(path):
        try:
            return datetime.strptime(path.name.removeprefix('留痕-')[:15], '%Y%m%d-%H%M%S')
        except ValueError:
            database = path / ('MicroMsg.db' if profile.version == 3 else 'session/session.db')
            try:
                return datetime.fromtimestamp(database.stat().st_mtime)
            except OSError:
                return None

    history = [(path, timestamp(path)) for path in paths if path.is_dir()]
    history.sort(key=lambda item: (item[1] or datetime.min, item[0]), reverse=True)
    latest = datetime.fromtimestamp(profile.last_backup) if profile.last_backup else timestamp(current)
    return [(current, latest), *history]


def load_registry(path: Path):
    try:
        data = json.loads(path.read_text(encoding='utf-8'))
    except FileNotFoundError:
        return {}, ''
    records = data.get('profiles')
    if records is None:
        if not data.get('archive') or not data.get('me'):
            return {}, ''
        archive = Archive(data['archive'], data['me'], int(data.get('version', 4)),
                          data.get('source', ''), data.get('media', ''))
        identifier = uuid4().hex
        return {identifier: archive}, identifier
    profiles = {identifier: Archive(**{**record, 'previous_archives': tuple(record.get('previous_archives', ()))})
                for identifier, record in records.items()}
    active = data.get('active')
    return profiles, active if active in profiles else next(iter(profiles), '')


def save_registry(path: Path, profiles: dict[str, Archive], active: str):
    path.parent.mkdir(parents=True, exist_ok=True)
    with NamedTemporaryFile(mode='w', encoding='utf-8', dir=path.parent, delete=False) as stream:
        temporary = Path(stream.name)
        try:
            json.dump({'profiles': {key: asdict(value) for key, value in profiles.items()}, 'active': active},
                      stream, ensure_ascii=False, indent=2)
        except BaseException:
            stream.close()
            temporary.unlink(missing_ok=True)
            raise
    try:
        temporary.replace(path)
    finally:
        temporary.unlink(missing_ok=True)


def due(profile: Archive, now: float, last_attempt: float | None = None) -> bool:
    return bool(profile.automatic and profile.source and profile.backup_dir
                and now >= max(profile.last_backup, profile.configured_at) + DAY
                and (last_attempt is None or now >= last_attempt + RETRY))


def backup(profile: Archive, identifier: str) -> tuple[Archive, list[str]]:
    if not profile.source or not profile.backup_dir:
        raise ValueError('请先设置原始微信目录和备份位置。')
    if len(identifier) != 32 or any(char not in '0123456789abcdef' for char in identifier):
        raise ValueError('档案标识无效。')
    folder = Path(profile.backup_dir) / ('留痕-' + identifier)
    target = folder / (datetime.now().strftime('%Y%m%d-%H%M%S') + '-' + uuid4().hex[:8])
    archive, _, warnings = import_account(Path(profile.source), target, profile.version, expected_wxid=profile.me)
    media = str(database_root(Path(profile.source), 3).parent) if profile.version == 3 and not profile.media else profile.media
    history = tuple(dict.fromkeys((*profile.previous_archives, profile.archive)))
    return replace(profile, archive=str(archive), last_backup=time(), media=media, previous_archives=history), warnings
