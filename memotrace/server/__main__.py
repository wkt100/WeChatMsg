'''启动：python -m memotrace.server --db-dir <db_storage> --me <wxid>。只监听 127.0.0.1。'''
import argparse

import uvicorn

from .app import create_app


def main() -> None:
    parser = argparse.ArgumentParser(description='留痕本地服务')
    parser.add_argument('--db-dir', required=True, help='解密后的 db_storage 目录')
    parser.add_argument('--me', required=True, help='自己的 wxid')
    parser.add_argument('--port', type=int, default=8765)
    parser.add_argument('--version', type=int, choices=(3, 4), default=4, help='微信数据库版本；3 时 --db-dir 指向 Msg 目录')
    parser.add_argument('--media-dir', default=None, help='图片所在目录（文件名为 md5.扩展名）')
    parser.add_argument('--xor-key', type=lambda s: int(s, 0), default=0, help='图片 .dat 的异或密钥，如 0x5a')
    args = parser.parse_args()
    app = create_app(args.db_dir, args.me, media_dir=args.media_dir, xor_key=args.xor_key, version=args.version)
    uvicorn.run(app, host='127.0.0.1', port=args.port)


if __name__ == '__main__':
    main()
