"""Import a local WeChat account into a separate MemoTrace database directory."""
from __future__ import annotations

import json
import re
import sys
from contextlib import closing
from pathlib import Path
from tempfile import TemporaryDirectory

from .db import find_shards, open_readonly
from .decrypt import decrypt_file
from .v3 import find_v3_shards


class ImportFailed(Exception):
    pass


def database_root(path: Path, version: int) -> Path:
    name = 'Msg' if version == 3 else 'db_storage'
    return (path if path.name.lower() == name.lower() else path / name).resolve()


def detect_account(source: Path, version: int):
    if sys.platform != 'win32':
        raise ImportFailed('自动导入需要 Windows 和已登录的桌面微信。')
    try:
        from wxManager.decrypt import get_info_v3, get_info_v4
        versions = Path(__file__).resolve().parents[2] / 'wxManager' / 'decrypt' / 'version_list.json'
        accounts = (get_info_v3(json.loads(versions.read_text(encoding='utf-8')))
                    if version == 3 else get_info_v4())
    except ModuleNotFoundError as error:
        raise ImportFailed(f'缺少旧版解密依赖 {error.name}，请先安装 requirements.txt。') from None
    except Exception:
        raise ImportFailed('旧版账号检测失败。请确认微信已登录、版本正确，且当前终端有权读取微信进程。') from None
    matches = {(account.wxid, account.key) for account in accounts
               if account and account.wx_dir and database_root(Path(account.wx_dir), version) == source
               and account.wxid and isinstance(account.key, str) and re.fullmatch('[0-9a-fA-F]{64}', account.key)}
    if len(matches) != 1:
        raise ImportFailed('未找到与目录对应的可解密账号。请登录该账号并核对微信版本和目录；旧检测器不支持所有版本。')
    return matches.pop()


def _inputs(source: Path, version: int):
    if version == 3:
        shards = {path.name: path for path in find_v3_shards(source / 'Multi')} if (source / 'Multi').is_dir() else {}
        shards.update({path.name: path for path in find_v3_shards(source)})
        if not shards or not (source / 'MicroMsg.db').is_file():
            raise ImportFailed('微信 3.x 目录需要 MicroMsg.db 和 MSG数字.db（可位于 Multi 子目录）。')
        media = [source / 'Emotion.db', *(source / 'Multi').glob('MediaMSG*.db'), *source.glob('MediaMSG*.db')]
        return [(source / 'MicroMsg.db', Path('MicroMsg.db'), True),
                *((path, Path(name), True) for name, path in shards.items()),
                *((path, path.relative_to(source), False) for path in media if path.is_file())]
    message_dir = source / 'message'
    shards = find_shards(message_dir, 'message') if message_dir.is_dir() else []
    if not shards or not (source / 'session' / 'session.db').is_file():
        raise ImportFailed('微信 4.x 目录需要 session/session.db 和 message/message_数字.db。')
    required = [source / 'session' / 'session.db', *shards]
    optional = [source / 'contact' / 'contact.db', source / 'hardlink' / 'hardlink.db', *find_shards(message_dir, 'media')]
    return ([(path, path.relative_to(source), True) for path in required]
            + [(path, path.relative_to(source), False) for path in optional if path.is_file()])


def _decrypt_one(key: str, source: Path, target: Path, version: int) -> bool:
    if version == 3:
        from wxManager.decrypt.decrypt_v3 import decrypt_db_file_v3
        from .v3_wal import WalError, merge_v3_wal

        wal = source.with_name(source.name + '-wal')

        def snapshot():
            states = []
            for path in (source, wal):
                try:
                    stat = path.stat()
                    states.append((stat.st_ino, stat.st_size, stat.st_mtime_ns))
                except FileNotFoundError:
                    states.append(None)
            return states

        before = snapshot()
        success, _detail = decrypt_db_file_v3(key, str(source), str(target))
        if success:
            merge_v3_wal(source, target, key)
            if snapshot() != before:
                raise WalError('导入时源数据库正在变化，请暂停收发消息后重试')
        return success
    return decrypt_file(key, source, target).ok


def import_account(raw_dir: Path, output: Path, version: int, *,
                   expected_wxid: str | None = None) -> tuple[Path, str, list[str]]:
    source = database_root(raw_dir.expanduser().resolve(), version)
    target = output.expanduser().resolve()
    if not source.is_dir():
        raise ImportFailed('找不到原始数据库目录，请选择微信账号目录或其中的数据库子目录。')
    if target.exists() or target.is_relative_to(source.parent):
        raise ImportFailed('输出必须是微信账号目录之外、尚不存在的新目录。')
    inputs = _inputs(source, version)
    wxid, key = detect_account(source, version)
    if expected_wxid is not None and wxid != expected_wxid:
        raise ImportFailed('当前微信账号与此档案不一致，未写入备份。')
    warnings = []
    target.parent.mkdir(parents=True, exist_ok=True)
    with TemporaryDirectory(prefix='.memotrace-import-', dir=target.parent) as temp:
        staging = Path(temp) / 'database'
        for original, relative, required in inputs:
            destination = staging / relative
            destination.parent.mkdir(parents=True, exist_ok=True)
            try:
                success = _decrypt_one(key, original, destination, version)
                if success:
                    with closing(open_readonly(destination)) as database:
                        database.execute('PRAGMA schema_version').fetchone()
            except Exception:
                success = False
            if not success:
                if required:
                    raise ImportFailed(f'导入失败：{relative}。请确认目录属于当前登录的账号，文件未损坏。')
                destination.unlink(missing_ok=True)
                warnings.append(str(relative))
        if target.exists():
            raise ImportFailed('输出目录已存在，未覆盖。')
        staging.rename(target)
    return target, wxid, warnings
