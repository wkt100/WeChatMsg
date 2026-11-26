'''FastAPI 只读接口：会话列表与消息分页。仅供本机使用。'''
from __future__ import annotations

import hashlib
import os
import re
import sqlite3
import threading
import urllib.request
from contextlib import asynccontextmanager, closing
from dataclasses import asdict
from itertools import islice
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import Literal, Optional
from urllib.parse import parse_qs
from zipfile import ZIP_DEFLATED, ZipFile

from fastapi import FastAPI, HTTPException, Query, Request, Response
from fastapi.responses import FileResponse, StreamingResponse
from starlette.background import BackgroundTask
from starlette.concurrency import run_in_threadpool

from ..core.db import VoiceStore, open_readonly
from ..core.v3_content import image_paths
from ..core.exports import export_csv, export_html, export_training_json
from ..core.hardlink import HardlinkStore
from ..core.video import RangeNotSatisfiable, iter_file, parse_range
from ..core.media import load_image, safe_join
from ..core.voice import MissingDependency, VoiceConverter, VoiceError
from ..core.search import SearchIndex
from ..core.store import ChatStore


def create_app(db_dir, me: str, media_dir=None, xor_key: int = 0, voice_decoder=None, voice_cache=None,
               version: int = 4) -> FastAPI:
    store = ChatStore(db_dir, me, version)
    root = Path(db_dir)
    voices = VoiceStore(root if version == 3 else root / 'message', version)
    converter = VoiceConverter(cache_dir=voice_cache, decoder=voice_decoder,
                               ffmpeg=str(Path(__file__).resolve().parents[2] / 'exporter' / 'ffmpeg.exe'))
    hardlinks = HardlinkStore(Path(db_dir) / 'hardlink' / 'hardlink.db')
    lock = threading.Lock()  # 单个只读连接集合，串行访问最稳妥

    @asynccontextmanager
    async def lifespan(app: FastAPI):
        yield
        store.close()
        voices.close()
        hardlinks.close()

    app = FastAPI(title='留痕', lifespan=lifespan)

    @app.get('/api/conversations')
    def conversations():
        with lock:
            sessions = store.sessions()
        return [asdict(s) for s in sessions]

    def sniff_image(data: bytes) -> str:
        if data.startswith(b'\x89PNG'):
            return 'image/png'
        if data.startswith((b'GIF87a', b'GIF89a')):
            return 'image/gif'
        if data.startswith(b'\xff\xd8'):
            return 'image/jpeg'
        if data.startswith((b'RIFF', b'WEBP')):
            return 'image/webp'
        return ''

    @app.get('/avatar/{username}')
    def avatar(username: str):
        '''真实头像：优先本地磁盘缓存，否则按联系人记录的头像 URL 下载一次并缓存。'''
        if not re.fullmatch(r'[\w@.-]{1,64}', username):
            raise HTTPException(status_code=404)
        if username == 'me':
            username = store.me  # 自己的头像：档案主人也在联系人表里
        with lock:
            known = username in store.contacts
            url = store.contacts.get(username).avatar_url if known else ''
        if not url:
            raise HTTPException(status_code=404)
        cache_dir = Path(os.getenv('LOCALAPPDATA') or Path.home()) / 'MemoTrace' / 'avatar-cache'
        try:
            cache_dir.mkdir(parents=True, exist_ok=True)
            target = cache_dir / (hashlib.sha256(url.encode()).hexdigest()[:32] + '.img')
            if target.exists():
                data = target.read_bytes()
            else:
                request = urllib.request.Request(url, headers={
                    'User-Agent': 'Mozilla/5.0 (Windows NT 10.0; Win64; x64)',
                    'Referer': 'https://weixin.qq.com/'})
                with urllib.request.urlopen(request, timeout=8) as response:
                    data = response.read(2 * 1024 * 1024 + 1)
                if len(data) > 2 * 1024 * 1024 or not sniff_image(data):
                    raise ValueError('不是图片')
                tmp = target.with_suffix('.part')
                tmp.write_bytes(data)
                os.replace(tmp, target)
        except (OSError, ValueError, urllib.error.URLError):
            raise HTTPException(status_code=404)  # 离线或缓存失败：前端回退到字母头像
        return Response(content=data, media_type=sniff_image(data),
                        headers={'Cache-Control': 'private, max-age=86400',
                                 'X-Content-Type-Options': 'nosniff'})

    @app.get('/api/conversations/{username}/messages')
    def messages(username: str, before: Optional[int] = None, after: Optional[int] = None,
                 limit: int = Query(50, ge=1, le=200)):
        from fastapi import HTTPException
        if before is not None and after is not None:
            raise HTTPException(status_code=422, detail='before 与 after 不能同时使用')
        with lock:
            page = store.history_after(username, after, limit) if after is not None else store.history(username, before, limit)
        return {'messages': [{**asdict(message), 'server_id': str(message.server_id)} for message in page.messages],
                'next_cursor': page.next_cursor}

    search_index = SearchIndex()  # 内存索引；会话首次被搜索时才建立

    @app.get('/api/conversations/{username}/search')
    def search(username: str, q: str = Query('', max_length=200), limit: int = Query(50, ge=1, le=200)):
        with lock:
            if not search_index.has(username):
                search_index.add(username, store.iter_parsed(username))
            hits = search_index.search(username, q, limit)
        return {'hits': [asdict(h) for h in hits]}

    @app.get('/api/conversations/{username}/seek')
    def seek(username: str, ts: int = Query(..., ge=0)):
        with lock:
            seq = store.shards.seek_time(username, ts)
        return {'sort_seq': seq}

    @app.get('/api/conversations/{username}/export/{format_name}')
    def export_conversation(username: str, format_name: Literal['csv', 'html', 'json'],
                            start: Optional[int] = Query(None, ge=-(2**63), le=2**63 - 1),
                            end: Optional[int] = Query(None, ge=-(2**63), le=2**63 - 1)):
        if start is not None and end is not None and start > end:
            raise HTTPException(status_code=422, detail='结束时间不能早于开始时间')
        if format_name == 'json' and username.lower().endswith('@chatroom'):
            raise HTTPException(status_code=422, detail='AI 训练 JSON 只支持私聊')

        def download():
            # 下载使用独立的只读连接，不在传输期间占用浏览接口的锁。
            with ChatStore(db_dir, me, version) as export_store:
                messages = export_store.iter_parsed(username, start, end, resolve_quotes=False)
                if format_name == 'csv':
                    chunks = export_csv(messages)
                elif format_name == 'html':
                    chunks = export_html(messages, export_store.contacts.display_name(username))
                else:
                    chunks = export_training_json(messages)
                # 合并小片段，避免每条消息触发一次线程调度和网络写入。
                while batch := list(islice(chunks, 128)):
                    yield ''.join(batch)

        mime = {'csv': 'text/csv', 'html': 'text/html', 'json': 'application/json'}[format_name]
        return StreamingResponse(download(), media_type=mime, headers={
            'Content-Disposition': f'attachment; filename="memotrace-chat.{format_name}"',
            'X-Content-Type-Options': 'nosniff',
            'Cross-Origin-Resource-Policy': 'same-origin',
            'Cache-Control': 'no-store',
        })

    def prepare_archive(sessions, format_name, start, end):
        directory = TemporaryDirectory(prefix='memotrace-export-')
        path = Path(directory.name) / 'memotrace-chats.zip'
        try:
            with ChatStore(db_dir, me, version) as export_store, ZipFile(path, 'w', ZIP_DEFLATED) as archive:
                for index, session in enumerate(sessions, 1):
                    name = ''.join(char if char.isalnum() or char in ' -_' else '_' for char in session.name)
                    name = name[:50].strip() or 'chat'
                    messages = export_store.iter_parsed(session.username, start, end, resolve_quotes=False)
                    if format_name == 'csv':
                        chunks = export_csv(messages)
                    elif format_name == 'html':
                        chunks = export_html(messages, session.name)
                    else:
                        chunks = export_training_json(messages)
                    with archive.open(f'{index:04d}-{name}.{format_name}', 'w', force_zip64=True) as entry:
                        while batch := list(islice(chunks, 128)):
                            entry.write(''.join(batch).encode('utf-8'))
            return FileResponse(path, media_type='application/zip', filename=path.name,
                                headers={'Cache-Control': 'no-store', 'X-Content-Type-Options': 'nosniff',
                                         'Cross-Origin-Resource-Policy': 'same-origin'},
                                background=BackgroundTask(directory.cleanup))
        except BaseException:
            directory.cleanup()
            raise

    @app.post('/api/export/batch/{format_name}')
    async def export_batch(format_name: Literal['csv', 'html', 'json'], request: Request):
        if request.headers.get('origin') != str(request.base_url).rstrip('/'):
            raise HTTPException(status_code=403, detail='只允许从本地留痕页面发起批量导出')
        if request.headers.get('content-type', '').split(';')[0] != 'application/x-www-form-urlencoded':
            raise HTTPException(status_code=415)
        body = bytearray()
        async for chunk in request.stream():
            body.extend(chunk)
            if len(body) > 2 * 1024 * 1024:
                raise HTTPException(status_code=413, detail='选择范围过大，请分批导出')
        try:
            form = parse_qs(body.decode('utf-8'), max_num_fields=30000)
            start, end = (int(form[key][0]) if key in form else None for key in ('start', 'end'))
            if any(value is not None and not -(2**63) <= value < 2**63 for value in (start, end)):
                raise ValueError
        except ValueError:
            raise HTTPException(status_code=422, detail='导出参数无效') from None
        if start is not None and end is not None and start > end:
            raise HTTPException(status_code=422, detail='结束时间不能早于开始时间')
        scope = form.get('scope', [''])[0]
        selected = set(form.get('username', []))
        if scope not in ('all', 'selected') or (scope == 'selected' and not selected):
            raise HTTPException(status_code=422, detail='请选择会话')
        available = await run_in_threadpool(conversations)
        if scope == 'selected' and selected - {item['username'] for item in available}:
            raise HTTPException(status_code=422, detail='包含不存在的会话')
        from ..core.sessions import Session

        sessions = [Session(**item) for item in available
                    if (scope == 'all' or item['username'] in selected)
                    and (format_name != 'json' or not item['is_group'])]
        if not sessions:
            raise HTTPException(status_code=422, detail='没有符合所选格式的会话')
        return await run_in_threadpool(prepare_archive, sessions, format_name, start, end)

    @app.get('/api/media/{username}/{server_id}')
    def media_file(username: str, server_id: int):
        from fastapi import HTTPException
        from fastapi.responses import Response
        if media_dir is None:
            raise HTTPException(status_code=404)
        with lock:
            row = store.shards.find_by_server_id(username, server_id)
            msg = store._parse(row, username) if row is not None and row['local_type'] == 3 else None
            paths = image_paths(row['packed_info_data']) if msg is not None and version == 3 else []
        for relative in paths:
            path = safe_join(media_dir, relative)
            found = load_image(path, xor_key) if path else None
            if found:
                return Response(content=found[0], media_type=found[1],
                                headers={'X-Content-Type-Options': 'nosniff', 'Cache-Control': 'private, max-age=3600'})
        md5 = msg.data.get('md5') if msg else None
        if not md5:
            raise HTTPException(status_code=404)
        for ext in ('jpg', 'png', 'gif', 'webp', 'dat'):
            path = safe_join(media_dir, md5 + '.' + ext)
            found = load_image(path, xor_key) if path else None
            if found:
                return Response(content=found[0], media_type=found[1],
                                headers={'X-Content-Type-Options': 'nosniff', 'Cache-Control': 'private, max-age=3600'})
        raise HTTPException(status_code=404)

    emoji_dir = Path(__file__).resolve().parents[2] / 'exporter' / 'resources' / 'emoji'
    builtin_emojis = {path.stem: path for path in emoji_dir.glob('*.png')}

    @app.get('/api/builtin-emojis')
    def emoji_names():
        return sorted(builtin_emojis)

    @app.get('/api/builtin-emojis/{name}')
    def builtin_emoji(name: str):
        from fastapi.responses import FileResponse
        if name not in builtin_emojis:
            raise HTTPException(status_code=404)
        return FileResponse(builtin_emojis[name], media_type='image/png')

    @app.get('/api/sticker/{username}/{server_id}')
    def sticker(username: str, server_id: int):
        from fastapi.responses import Response
        from ..core.media import MAX_MEDIA_BYTES, sniff_image
        database = root / 'Emotion.db'
        if version != 3 or not database.is_file():
            raise HTTPException(status_code=404)
        with lock:
            row = store.shards.find_by_server_id(username, server_id)
            message = store._parse(row, username) if row is not None and row['local_type'] == 47 else None
        md5 = message.data.get('md5') if message else None
        if md5:
            try:
                with closing(open_readonly(database)) as connection:
                    candidates = connection.execute(
                        'SELECT CASE WHEN length(Data) <= ? THEN Data END, CASE WHEN length(Thumb) <= ? THEN Thumb END '
                        'FROM EmotionItem WHERE MD5 IN (?, ?) LIMIT 1', (MAX_MEDIA_BYTES, MAX_MEDIA_BYTES, md5, md5.upper())
                    ).fetchone()
                for data in candidates or ():
                    kind = sniff_image(data[:16]) if isinstance(data, bytes) else None
                    if kind:
                        return Response(content=data, media_type=kind[1], headers={'X-Content-Type-Options': 'nosniff'})
            except sqlite3.Error:
                pass
        raise HTTPException(status_code=404)

    @app.get('/api/voice/{username}/{server_id}')
    def voice_file(username: str, server_id: int):
        from fastapi import HTTPException
        from fastapi.responses import Response
        with lock:
            row = store.shards.find_by_server_id(username, server_id)
            silk = voices.get(server_id) if row is not None and row['local_type'] == 34 else None
        if not silk:
            raise HTTPException(status_code=404)
        try:
            mp3 = converter.to_mp3(silk)
        except MissingDependency as exc:
            raise HTTPException(status_code=503, detail=str(exc))
        except VoiceError as exc:
            raise HTTPException(status_code=422, detail=str(exc))
        return Response(content=mp3, media_type='audio/mpeg',
                        headers={'X-Content-Type-Options': 'nosniff', 'Cache-Control': 'private, max-age=3600'})

    @app.get('/api/video/{username}/{server_id}')
    def video_file(username: str, server_id: int, request: Request):
        from fastapi import HTTPException
        from fastapi.responses import Response, StreamingResponse
        if media_dir is None:
            raise HTTPException(status_code=404)
        with lock:
            row = store.shards.find_by_server_id(username, server_id)
            msg = store._parse(row, username) if row is not None and row['local_type'] == 43 else None
            rel = hardlinks.video_path(msg.data['md5']) if msg and msg.data.get('md5') else None
        path = safe_join(media_dir, rel) if rel else None
        if path is None or path.suffix.lower() != '.mp4' or not path.is_file():
            raise HTTPException(status_code=404)
        size = path.stat().st_size
        base = {'Accept-Ranges': 'bytes', 'X-Content-Type-Options': 'nosniff', 'Cache-Control': 'private, max-age=3600'}
        try:
            rng = parse_range(request.headers.get('range'), size)
        except RangeNotSatisfiable:
            return Response(status_code=416, headers={**base, 'Content-Range': 'bytes */%d' % size})
        if rng is None:
            return StreamingResponse(iter_file(path, 0, size - 1), media_type='video/mp4',
                                     headers={**base, 'Content-Length': str(size)})
        start, end = rng
        return StreamingResponse(iter_file(path, start, end), status_code=206, media_type='video/mp4',
                                 headers={**base, 'Content-Length': str(end - start + 1),
                                          'Content-Range': 'bytes %d-%d/%d' % (start, end, size)})

    @app.get('/api/file/{username}/{server_id}')
    def download_file(username: str, server_id: int):
        import re
        from urllib.parse import quote
        from fastapi import HTTPException
        from fastapi.responses import FileResponse
        if media_dir is None:
            raise HTTPException(status_code=404)
        with lock:
            row = store.shards.find_by_server_id(username, server_id)
            msg = store._parse(row, username) if row is not None else None
        if not msg or msg.kind != 'file' or not msg.data.get('md5') or not msg.data.get('ext'):
            raise HTTPException(status_code=404)
        path = safe_join(Path(media_dir) / 'files', msg.data['md5'] + '.' + msg.data['ext'])
        if path is None or not path.is_file():
            raise HTTPException(status_code=404)
        name = re.sub(r'[\x00-\x1f\x7f"\\/:*?<>|]', '_', msg.data.get('name') or 'file').strip() or 'file'
        headers = {
            'Content-Disposition': "attachment; filename*=UTF-8''" + quote(name),
            'X-Content-Type-Options': 'nosniff',
            'Cache-Control': 'private, max-age=3600',
        }
        return FileResponse(path, media_type='application/octet-stream', headers=headers)

    index_file = Path(__file__).resolve().parent.parent / 'web' / 'index.html'

    @app.get('/', include_in_schema=False)
    def index():
        from fastapi.responses import FileResponse
        return FileResponse(index_file, media_type='text/html')

    return app
