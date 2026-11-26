"""Serve the launcher's saved archives from one local reader."""
from __future__ import annotations

import sqlite3
from asyncio import Lock
from contextlib import AsyncExitStack, asynccontextmanager
from dataclasses import dataclass

from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import JSONResponse, RedirectResponse
from starlette.concurrency import run_in_threadpool
from starlette.middleware.trustedhost import TrustedHostMiddleware

from .app import create_app
from ..core.archive_registry import list_snapshots, snapshot_id, snapshot_map


@dataclass
class Reader:
    app: FastAPI
    resources: AsyncExitStack
    identity: tuple
    users: int = 0
    retired: bool = False


def create_archive_app(profiles, initial: str, *, snapshots=None) -> FastAPI:
    readers = {}
    lock = Lock()

    @asynccontextmanager
    async def lifespan(app):
        try:
            yield
        finally:
            for reader in readers.values():
                await reader.resources.aclose()

    hub = FastAPI(lifespan=lifespan, docs_url=None, redoc_url=None, openapi_url=None)
    hub.add_middleware(TrustedHostMiddleware, allowed_hosts=['127.0.0.1', 'localhost'])

    @hub.get('/')
    def index():
        if initial not in profiles():
            raise HTTPException(status_code=404, detail='未找到已保存的档案')
        return RedirectResponse(hub.url_path_for('archive', archive_id=initial, path=''))

    @hub.get('/api/archives')
    def archives():
        result = []
        for identifier, profile in profiles().items():
            entry = {'id': identifier, 'name': profile.label, 'version': profile.version,
                     'active': identifier == initial, 'snapshots': []}
            try:
                history = list_snapshots(profile, identifier)[1:]
            except (OSError, ValueError):
                history = []
            for path, date in history:
                entry['snapshots'].append({
                    'id': snapshot_id(identifier, path),
                    'date': date.strftime('%Y-%m-%d %H:%M') if date else '',
                })
            result.append(entry)
        return JSONResponse(result, headers={'Cache-Control': 'no-store'})

    async def archive(scope, receive, send):
        identifier = scope['path_params']['archive_id']
        profile = profiles().get(identifier)
        if profile is None:
            extra = snapshots() if snapshots is not None else snapshot_map(profiles())
            profile = extra.get(identifier)
        if profile is None:
            await JSONResponse({'detail': '未找到该档案'}, status_code=404)(scope, receive, send)
            return
        identity = (profile.archive, profile.me, profile.version, profile.media)
        try:
            async with lock:
                reader = readers.get(identifier)
                if reader is None or reader.identity != identity:
                    app = await run_in_threadpool(create_app, profile.archive, profile.me,
                                                  media_dir=profile.media or None, version=profile.version)
                    resources = AsyncExitStack()
                    await resources.enter_async_context(app.router.lifespan_context(app))
                    if reader is not None:
                        reader.retired = True
                        if not reader.users:
                            await reader.resources.aclose()
                    reader = Reader(app, resources, identity)
                    readers[identifier] = reader
                reader.users += 1
        except (OSError, ValueError, RuntimeError, sqlite3.Error):
            await JSONResponse({'detail': '无法打开该档案，请检查档案目录是否可用'}, status_code=503)(scope, receive, send)
            return
        try:
            await reader.app(scope, receive, send)
        finally:
            async with lock:
                reader.users -= 1
                if reader.retired and not reader.users:
                    await reader.resources.aclose()

    hub.mount('/archive/{archive_id}', archive, name='archive')
    return hub
