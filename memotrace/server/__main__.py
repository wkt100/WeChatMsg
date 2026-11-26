'''启动留痕本地服务，只监听 127.0.0.1。

不带参数时读取本机档案清单，直接打开上次使用的档案，
网页右上角「切换档案」可切换到其他已导入的用户，
全程无需再手动选择路径。
'''
import argparse
import threading
import webbrowser
from multiprocessing import freeze_support
from pathlib import Path
from uuid import uuid4

import uvicorn

from .app import create_app


def open_browser_later(port: int, path: str = '/'):
    timer = threading.Timer(2.0, lambda: webbrowser.open(f'http://127.0.0.1:{port}{path}'))
    timer.daemon = True
    timer.start()


def main() -> None:
    parser = argparse.ArgumentParser(description='留痕本地服务')
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument('--db-dir', help='解密后的数据库目录；省略时自动打开已保存的档案')
    mode.add_argument('--raw-dir', type=Path, help='原始微信账号目录或数据库子目录')
    parser.add_argument('--output-dir', type=Path, help='保存解密副本的新目录，仅与 --raw-dir 一起使用')
    parser.add_argument('--me', help='自己的 wxid；原始目录模式自动识别')
    parser.add_argument('--port', type=int, default=8765)
    parser.add_argument('--version', type=int, choices=(3, 4), default=4, help='微信数据库版本；3 时 --db-dir 指向 Msg 目录')
    parser.add_argument('--media-dir', default=None, help='图片所在目录（文件名为 md5.扩展名）')
    parser.add_argument('--xor-key', type=lambda s: int(s, 0), default=0, help='图片 .dat 的异或密钥，如 0x5a')
    args = parser.parse_args()

    from ..core.archive_registry import Archive, REGISTRY_PATH, load_registry, save_registry, snapshot_map

    def load_saved():
        try:
            return load_registry(REGISTRY_PATH)
        except (OSError, ValueError, TypeError, AttributeError) as error:
            parser.exit(1, f'无法读取档案清单 {REGISTRY_PATH}：{error}\n'
                           '为避免覆盖已有档案，本次未启动。请先检查该文件。\n')

    if args.output_dir is not None and args.raw_dir is None:
        parser.error('--output-dir 仅与 --raw-dir 一起使用')

    if args.raw_dir is not None:
        if args.output_dir is None:
            parser.error('--raw-dir 需要 --output-dir')
        if args.me is not None:
            parser.error('--raw-dir 模式会自动识别账号，不需要 --me')
        from ..core.import_account import ImportFailed, database_root, import_account

        raw_root = args.raw_dir.expanduser().resolve()
        if args.version == 3 and args.media_dir is None:
            args.media_dir = database_root(raw_root, 3).parent
        print('正在识别微信账号并解密数据库，请保持微信登录…', flush=True)
        try:
            args.db_dir, args.me, warnings = import_account(raw_root, args.output_dir, args.version)
        except (ImportFailed, OSError) as error:
            parser.exit(1, f'导入失败：{error}\n')
        for warning in warnings:
            print(f'跳过无法导入的可选数据库：{warning}')
        print(f'导入完成：{args.db_dir}', flush=True)
        profiles, _ = load_saved()
        identifier = uuid4().hex
        media_path = str(database_root(raw_root, 3).parent) if args.version == 3 else ''
        profiles[identifier] = Archive(str(args.db_dir), args.me, args.version,
                                       source=str(raw_root), media=media_path)
        save_registry(REGISTRY_PATH, profiles, identifier)
        print('已记入档案清单，下次直接运行 python -m memotrace.server 即可打开。', flush=True)
        open_browser_later(args.port)
        app = create_app(args.db_dir, args.me, media_dir=args.media_dir, xor_key=args.xor_key, version=args.version)
        uvicorn.run(app, host='127.0.0.1', port=args.port)
        return

    if args.db_dir is not None:
        profiles, active = load_saved()
        target = Path(args.db_dir).expanduser().resolve()
        try:
            match_id = next((key for key, profile in profiles.items()
                             if Path(profile.archive).resolve() == target), None)
        except OSError:
            match_id = None
        if match_id is None:
            if not args.me:
                parser.error('--db-dir 需要 --me（仅首次需要；之后运行 python -m memotrace.server 即可打开）')
            match_id = uuid4().hex
            profiles[match_id] = Archive(str(target), args.me, args.version, media=args.media_dir or '')
            save_registry(REGISTRY_PATH, profiles, match_id)
            me, version, media_dir = args.me, args.version, args.media_dir
            print('已记入档案清单，下次无需再传 --db-dir / --me。', flush=True)
        else:
            profile = profiles[match_id]
            me, version = args.me or profile.me, profile.version
            media_dir = args.media_dir or (profile.media or None)
            if active != match_id:
                save_registry(REGISTRY_PATH, profiles, match_id)
            print(f'打开已保存的档案「{profile.label}」（微信 {version}.x）。', flush=True)
        open_browser_later(args.port)
        app = create_app(args.db_dir, me, media_dir=media_dir, xor_key=args.xor_key, version=version)
        uvicorn.run(app, host='127.0.0.1', port=args.port)
        return

    profiles, active = load_saved()
    if not profiles:
        parser.exit(1, '还没有已保存的档案。请任选一种方式添加：\n'
                       '  1. 双击「启动留痕.cmd」，用「添加已有」或「导入原始目录」建档\n'
                       '  2. python -m memotrace.server --db-dir <解密目录> --me <你的wxid>\n')
    profile = profiles[active]
    print(f'共 {len(profiles)} 个已保存档案，正在打开「{profile.label}」…', flush=True)
    print('网页右上角「切换档案」可随时切换到其他已导入的用户。', flush=True)
    open_browser_later(args.port)
    from .archive_app import create_archive_app
    app = create_archive_app(lambda: profiles, active, snapshots=lambda: snapshot_map(profiles))
    uvicorn.run(app, host='127.0.0.1', port=args.port)


if __name__ == '__main__':
    freeze_support()
    main()
