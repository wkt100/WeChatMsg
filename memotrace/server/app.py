'''FastAPI 只读接口：会话列表与消息分页。仅供本机使用。'''
from __future__ import annotations

import threading
from contextlib import asynccontextmanager
from dataclasses import asdict
from pathlib import Path
from typing import Optional

from fastapi import FastAPI, Query, Request

from ..core.db import VoiceStore
from ..core.hardlink import HardlinkStore
from ..core.video import RangeNotSatisfiable, iter_file, parse_range
from ..core.media import load_image, safe_join
from ..core.voice import MissingDependency, VoiceConverter, VoiceError
from ..core.search import SearchIndex
from ..core.sessions import load_sessions
from ..core.store import ChatStore


def create_app(db_dir, me: str, media_dir=None, xor_key: int = 0, voice_decoder=None, voice_cache=None,
               version: int = 4) -> FastAPI:
    store = ChatStore(db_dir, me, version)
    voices = VoiceStore(Path(db_dir) / 'message') if version == 4 else VoiceStore(Path(db_dir) / '__none__')
    converter = VoiceConverter(cache_dir=voice_cache, decoder=voice_decoder)
    hardlinks = HardlinkStore(Path(db_dir) / 'hardlink' / 'hardlink.db')
    session_db = Path(db_dir) / 'session' / 'session.db'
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

    @app.get('/api/conversations/{username}/messages')
    def messages(username: str, before: Optional[int] = None, after: Optional[int] = None,
                 limit: int = Query(50, ge=1, le=200)):
        from fastapi import HTTPException
        if before is not None and after is not None:
            raise HTTPException(status_code=422, detail='before 与 after 不能同时使用')
        with lock:
            page = store.history_after(username, after, limit) if after is not None else store.history(username, before, limit)
        return {'messages': [asdict(m) for m in page.messages], 'next_cursor': page.next_cursor}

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

    @app.get('/api/media/{username}/{server_id}')
    def media_file(username: str, server_id: int):
        from fastapi import HTTPException
        from fastapi.responses import Response
        if media_dir is None:
            raise HTTPException(status_code=404)
        with lock:
            row = store.shards.find_by_server_id(username, server_id)
            msg = store._parse(row, username) if row is not None and row['local_type'] == 3 else None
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
