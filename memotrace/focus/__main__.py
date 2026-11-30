'''命令行入口：单人消息增量同步并导出 AI 训练 JSON。

示例：
  python -m memotrace.focus --conversation wxid_friend --raw-dir "D:\\微信数据\\账号" --workspace "D:\\留痕关注"
  python -m memotrace.focus --kind group_member --conversation 12345@chatroom --member wxid_a ...
  python -m memotrace.focus --export-only --workspace "D:\\留痕关注"   # 只导出已有数据
'''
import argparse
import threading

from ..core.focus import (KIND_LABELS, FocusConfig, SyncError, export_html_file,
                         export_training_dataset_files, export_training_json_file, run_loop)


def main() -> None:
    parser = argparse.ArgumentParser(description='单人消息增量同步并导出 AI 训练 JSON')
    parser.add_argument('--kind', choices=list(KIND_LABELS), default='private',
                        help='关注类型：好友私聊 / 群聊全部发言 / 群内指定成员')
    parser.add_argument('--conversation', help='好友 wxid 或群聊 wxid')
    parser.add_argument('--member', default='', help='群内成员 wxid（--kind group_member 时必填）')
    parser.add_argument('--raw-dir', help='原始微信账号目录，同步期间保持对应微信登录')
    parser.add_argument('--workspace', help='数据保存目录')
    parser.add_argument('--me', default='', help='本人 wxid，用于核对登录账号')
    parser.add_argument('--version', type=int, choices=(3, 4), default=4, help='微信数据库版本')
    parser.add_argument('--interval', type=int, default=30, help='同步间隔秒数，最小 5')
    parser.add_argument('--no-backfill', action='store_true', help='首次同步不回溯历史，只同步新消息')
    parser.add_argument('--no-auto-export', action='store_true', help='同步后不自动更新训练 JSON')
    parser.add_argument('--export-only', action='store_true', help='只把已有数据导出为训练 JSON，不登录不同步')
    parser.add_argument('--html-only', action='store_true', help='只把已有数据导出为可浏览的 HTML，不登录不同步')
    args = parser.parse_args()

    if args.export_only or args.html_only:
        if not args.workspace:
            parser.error('需要 --workspace')
        if args.html_only:
            path = export_html_file(args.workspace)
            print(f'消息查看页已生成：{path}')
            return
        count = export_training_json_file(args.workspace)
        train_path, dev_path = export_training_dataset_files(args.workspace)
        print(f'导出完成：{count} 条消息。')
        print(f'训练集：{train_path}')
        print(f'验证集：{dev_path}')
        return
    if not (args.conversation and args.raw_dir and args.workspace):
        parser.error('--conversation、--raw-dir 和 --workspace 必须同时提供')
    config = FocusConfig(kind=args.kind, conversation=args.conversation, member=args.member,
                         raw_dir=args.raw_dir, workspace=args.workspace, version=args.version,
                         interval=args.interval, backfill=not args.no_backfill,
                         auto_export=not args.no_auto_export, me=args.me)
    stop = threading.Event()
    try:
        run_loop(config, stop, print)
    except SyncError as error:
        parser.exit(1, f'配置错误：{error}\n')
    except KeyboardInterrupt:
        stop.set()
        print('已停止单人同步。')


if __name__ == '__main__':
    main()
