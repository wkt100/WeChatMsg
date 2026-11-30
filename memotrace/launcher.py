"""Windows launcher for local archives and opt-in backups."""
from __future__ import annotations

import json
import os
import queue
import re
import shutil
import socket
import threading
import tkinter as tk
import webbrowser
from dataclasses import asdict, replace
from datetime import datetime
from multiprocessing import freeze_support
from pathlib import Path
from time import time
from tkinter import filedialog, messagebox, ttk
from uuid import uuid4

import uvicorn

from .core.archive_registry import (Archive, REGISTRY_PATH, backup, due, find_archives, list_snapshots,
                                    load_registry, save_registry, snapshot_id, snapshot_map)
from .core.exports import FORMAT_LABELS
from .core.focus import (KIND_LABELS, FocusConfig, SyncError, export_html_file,
                         export_training_dataset_files, export_training_json_file,
                         recent_messages, run_loop)
from .core.import_account import database_root, import_account
from .core.store import ChatStore
from .server.archive_app import create_archive_app

CONFIG = REGISTRY_PATH

# 与 Web 阅读界面一致的品牌配色
ACCENT = '#07c160'
ACCENT_DARK = '#059a4c'
BG = '#f3f5f4'
PANEL = '#ffffff'
TEXT = '#1c2b25'
MUTED = '#5b6d65'
LINE = '#d5dfd8'
SEL = '#e1f6ea'
FONT = 'Microsoft YaHei UI'


def _apply_style(window):
    """统一启动器外观：clam 主题 + 品牌绿配色（零额外依赖）。"""
    style = ttk.Style(window)
    try:
        style.theme_use('clam')
    except tk.TclError:
        pass  # 极少数环境无 clam：退回默认主题，仅应用配色
    window.configure(background=BG)
    style.configure('.', background=BG, foreground=TEXT, font=(FONT, 10))
    style.configure('TFrame', background=BG)
    style.configure('TLabel', background=BG, foreground=TEXT)
    style.configure('Muted.TLabel', foreground=MUTED)
    style.configure('TButton', padding=(12, 6), background=PANEL, bordercolor=LINE)
    style.map('TButton',
              background=[('disabled', BG), ('pressed', SEL), ('active', SEL)],
              foreground=[('disabled', MUTED)],
              bordercolor=[('focus', ACCENT), ('active', ACCENT)])
    style.configure('Accent.TButton', padding=(12, 6), background=ACCENT, foreground='#ffffff',
                    bordercolor=ACCENT, font=(FONT, 10, 'bold'))
    style.map('Accent.TButton',
              background=[('disabled', '#b7e8cd'), ('pressed', ACCENT_DARK), ('active', ACCENT_DARK)],
              foreground=[('disabled', '#ffffff')],
              bordercolor=[('disabled', '#b7e8cd'), ('active', ACCENT_DARK)])
    style.configure('TEntry', padding=5, fieldbackground=PANEL, bordercolor=LINE)
    style.map('TEntry', bordercolor=[('focus', ACCENT)])
    style.configure('TCombobox', padding=4, fieldbackground=PANEL, bordercolor=LINE)
    style.map('TCombobox', bordercolor=[('focus', ACCENT)])
    style.configure('TCheckbutton', background=BG)
    style.configure('Treeview', rowheight=30, background=PANEL, fieldbackground=PANEL,
                    bordercolor=LINE, font=(FONT, 10))
    style.configure('Treeview.Heading', background=BG, foreground=MUTED,
                    font=(FONT, 10, 'bold'), padding=(6, 4))
    style.map('Treeview', background=[('selected', ACCENT)], foreground=[('selected', '#ffffff')])
    style.configure('Vertical.TScrollbar', background=PANEL, troughcolor=BG,
                    bordercolor=BG, arrowcolor=MUTED)
    style.configure('User.TButton', padding=(14, 9), anchor='w', background=PANEL,
                    bordercolor=LINE, font=(FONT, 10, 'bold'))
    style.map('User.TButton',
              background=[('pressed', SEL), ('active', SEL)],
              bordercolor=[('focus', ACCENT), ('active', ACCENT)])


class Launcher:
    def __init__(self, window):
        self.window = window
        self.events = queue.Queue()
        self.busy = False
        self.attempts = {}
        self.reader = None
        self.reader_thread = None
        self.address = ''
        self.pending_reader = None
        self.snapshot_readers = {}
        self.snapshot_paths = []
        self.user_buttons = {}
        self.current = ''
        self.focus_job = None  # {'config': FocusConfig, 'stop': Event}；None 表示未在同步
        self.preview_key = ''  # 上次预览的 (工作区, 文件修改时间)，用于跳过无变化的重建
        try:
            self.profiles, self.active = load_registry(CONFIG)
        except (OSError, ValueError, TypeError, AttributeError):
            messagebox.showerror('无法读取档案清单', f'为避免覆盖已有设置，启动器未打开。请先检查：\n{CONFIG}', parent=window)
            window.destroy()
            return
        self.status = tk.StringVar(value='单击选中用户，双击打开聊天记录；新增用户只需导入一次。')
        window.title('留痕 · 本地档案管理')
        window.geometry('900x700')
        window.minsize(760, 560)
        _apply_style(window)
        frame = ttk.Frame(window, padding=20)
        frame.pack(fill='both', expand=True)
        header = ttk.Frame(frame)
        header.pack(anchor='w', fill='x', pady=(0, 12))
        tk.Frame(header, width=6, height=24, background=ACCENT).pack(side='left', padx=(0, 10))
        ttk.Label(header, text='本地聊天档案', font=(FONT, 17, 'bold')).pack(side='left')
        ttk.Label(frame, text='单击选中用户，双击打开聊天记录', font=('Microsoft YaHei UI', 11, 'bold')).pack(anchor='w')
        self.users = ttk.Frame(frame)
        self.users.pack(fill='x', pady=(5, 0))
        bar = ttk.Frame(frame)
        bar.pack(fill='x', pady=(6, 12))
        for title, action in (('添加已有', lambda: self.add(False)),
                              ('导入原始目录', lambda: self.add(True)), ('删除档案', self.delete_archive)):
            ttk.Button(bar, text=title, command=action).pack(side='left', padx=(0, 6))

        self.snapshot_heading = tk.StringVar(value='备份快照')
        ttk.Label(frame, textvariable=self.snapshot_heading, font=('Microsoft YaHei UI', 11, 'bold')).pack(anchor='w')
        snapshot_table = ttk.Frame(frame)
        snapshot_table.pack(fill='x', pady=(5, 0))
        self.snapshots = ttk.Treeview(snapshot_table, columns=('time', 'folder'), show='tree headings',
                                      selectmode='browse', height=4)
        for column, title, width in (('#0', '状态', 115), ('time', '备份时间', 155), ('folder', '快照文件夹', 305)):
            self.snapshots.heading(column, text=title)
            self.snapshots.column(column, width=width, stretch=column == 'folder')
        snapshot_scroll = ttk.Scrollbar(snapshot_table, orient='vertical', command=self.snapshots.yview)
        self.snapshots.configure(yscrollcommand=snapshot_scroll.set)
        self.snapshots.pack(side='left', fill='both', expand=True)
        snapshot_scroll.pack(side='right', fill='y')
        backup_bar = ttk.Frame(frame)
        backup_bar.pack(fill='x', pady=(6, 10))
        self.open_snapshot_button = ttk.Button(backup_bar, text='打开选中快照', command=self.open_snapshot)
        self.open_snapshot_button.pack(side='left', padx=(0, 6))
        self.sync_button = ttk.Button(backup_bar, text='同步最新消息', command=self.manual_backup,
                                      style='Accent.TButton')
        self.sync_button.pack(side='left', padx=(0, 6))
        self.settings_button = ttk.Button(backup_bar, text='备份设置', command=self.settings)
        self.settings_button.pack(side='left')
        self.focus_button = ttk.Button(backup_bar, text='单人同步', command=self.focus_button_click)
        self.focus_button.pack(side='left', padx=(6, 0))
        self.delete_snapshot_button = ttk.Button(backup_bar, text='删除选中快照', command=self.delete_snapshot)
        self.delete_snapshot_button.pack(side='right')
        self.snapshots.tag_configure('odd', background='#f7f9f8')
        ttk.Label(frame, textvariable=self.status, wraplength=620, justify='left',
                  style='Muted.TLabel').pack(anchor='w', pady=(0, 10))
        self.preview_heading = tk.StringVar(value='消息同步预览')
        ttk.Label(frame, textvariable=self.preview_heading, font=('Microsoft YaHei UI', 11, 'bold')).pack(anchor='w')
        preview_table = ttk.Frame(frame)
        preview_table.pack(fill='both', expand=True, pady=(5, 0))
        self.preview = ttk.Treeview(preview_table, columns=('time', 'sender', 'kind', 'content'),
                                    show='headings', selectmode='browse', height=6)
        for column, title, width in (('time', '时间', 125), ('sender', '发送人', 90),
                                     ('kind', '类型', 70), ('content', '内容', 395)):
            self.preview.heading(column, text=title)
            self.preview.column(column, width=width, stretch=column == 'content')
        preview_scroll = ttk.Scrollbar(preview_table, orient='vertical', command=self.preview.yview)
        self.preview.configure(yscrollcommand=preview_scroll.set)
        self.preview.pack(side='left', fill='both', expand=True)
        preview_scroll.pack(side='right', fill='y')
        self.snapshots.bind('<<TreeviewSelect>>', lambda event: self.update_snapshot_buttons())
        self.snapshots.bind('<Double-1>', lambda event: self.open_snapshot() if self.snapshots.identify_row(event.y) else None)
        self.snapshots.bind('<Return>', lambda event: self.open_snapshot())
        self.refresh(self.active)
        window.protocol('WM_DELETE_WINDOW', self.close)
        window.after(150, self.poll)
        window.after(1000, self.tick)

    def selected(self):
        return self.current if self.current in self.profiles else ''

    def refresh(self, selected=''):
        self.current = selected if selected in self.profiles else ''
        for button in self.user_buttons.values():
            button.destroy()
        self.user_buttons.clear()
        if not self.profiles:
            ttk.Label(self.users, text='还没有档案，请用「添加已有」或「导入原始目录」添加。',
                      style='Muted.TLabel').pack(anchor='w', pady=4)
        for identifier, profile in self.profiles.items():
            last = datetime.fromtimestamp(profile.last_backup).strftime('%Y-%m-%d %H:%M') if profile.last_backup else ''
            text = f'{profile.label}（微信 {profile.version}.x）' + (f'｜最近备份 {last}' if last else '｜未备份')
            button = ttk.Button(self.users, text=text, width=52,
                                style='Accent.TButton' if identifier == self.current else 'User.TButton',
                                command=lambda identifier=identifier: self.select_user(identifier))
            button.bind('<Double-Button-1>', lambda event, identifier=identifier: self.open_archive(identifier))
            button.pack(fill='x', pady=3)
            self.user_buttons[identifier] = button
        self.refresh_snapshots()
        self.refresh_preview()

    def select_user(self, identifier):
        if identifier not in self.profiles or self.busy:
            return
        self.current = identifier
        for key, button in self.user_buttons.items():
            button.configure(style='Accent.TButton' if key == identifier else 'User.TButton')
        self.refresh_snapshots()
        self.refresh_preview()
        self.update_snapshot_buttons()

    def refresh_snapshots(self):
        identifier = self.selected()
        profile = self.profiles.get(identifier)
        self.snapshots.delete(*self.snapshots.get_children())
        self.snapshot_paths = []
        if profile is None:
            self.snapshot_heading.set('备份快照 · 请先点击上方用户')
        else:
            try:
                snapshots = list_snapshots(profile, identifier)
            except (OSError, ValueError):
                snapshots = [(Path(profile.archive), None)]
            self.snapshot_heading.set(f'备份快照 · {profile.label}（{len(snapshots)}）')
            for index, (path, date) in enumerate(snapshots):
                self.snapshot_paths.append(path)
                self.snapshots.insert('', 'end', iid=str(index), text='最新档案' if index == 0 else '历史快照',
                                      values=(date.strftime('%Y-%m-%d %H:%M:%S') if date else '—', path.name),
                                      tags=('odd',) if index % 2 else ())
            self.snapshots.selection_set('0')
        self.update_snapshot_buttons()

    def update_snapshot_buttons(self):
        selected = self.selected() in self.profiles and not self.busy
        self.open_snapshot_button.configure(state='normal' if selected and self.snapshots.selection() else 'disabled')
        self.sync_button.configure(state='normal' if selected else 'disabled')
        self.settings_button.configure(state='normal' if selected else 'disabled')
        history = self.snapshots.selection() and int(self.snapshots.selection()[0]) > 0
        self.delete_snapshot_button.configure(state='normal' if selected and history else 'disabled')

    def focus_workspace(self):
        '''当前关注同步的工作区：正在同步时用运行中的配置，否则用已保存的配置。'''
        if self.focus_job:
            return self.focus_job['config'].workspace
        profile = self.profiles.get(self.selected())
        if profile is None or not profile.focus_config:
            return ''
        try:
            return FocusConfig(**json.loads(profile.focus_config)).workspace
        except (ValueError, TypeError):
            return ''

    def refresh_preview(self):
        '''把最近同步到的消息填进预览表格。'''
        workspace = self.focus_workspace()
        if not workspace:
            self.preview_heading.set('消息同步预览 · 尚未配置单人同步')
            self.preview.delete(*self.preview.get_children())
            self.preview_key = ''
            return
        try:
            stamp = (Path(workspace) / 'messages.jsonl').stat().st_mtime_ns
        except OSError:
            stamp = 0
        if (workspace, stamp) == getattr(self, 'preview_key', None):
            return  # 文件没有变化，不必重建表格
        self.preview_key = (workspace, stamp)
        self.preview.delete(*self.preview.get_children())
        try:
            messages = recent_messages(workspace, limit=60)
        except OSError:
            messages = []
        if not messages:
            self.preview_heading.set(f'消息同步预览 · {Path(workspace).name}（暂无消息）')
            return
        self.preview_heading.set(f'消息同步预览 · {Path(workspace).name}（最近 {len(messages)} 条）')
        for message in messages:
            stamp_text = datetime.fromtimestamp(message.create_time).strftime('%m-%d %H:%M:%S')
            sender = '我' if message.is_sender else (message.sender_name or message.sender or '对方')
            content = message.text.replace('\n', ' ').strip()
            if len(content) > 120:
                content = content[:120] + '…'
            self.preview.insert('', 'end', values=(stamp_text, sender, FORMAT_LABELS.get(message.kind, '未知类型'), content))
        children = self.preview.get_children()
        if children:
            self.preview.see(children[-1])

    def open_snapshot(self):
        identifier = self.selected()
        selection = self.snapshots.selection()
        if self.busy or identifier not in self.profiles or not selection:
            return
        index = int(selection[0])
        if index == 0:
            self.open_archive()
            return
        path = self.snapshot_paths[index]
        if not path.is_dir():
            self.refresh_snapshots()
            self.status.set('所选快照已移动或删除。')
            return
        profile = self.profiles[identifier]
        route_id = snapshot_id(identifier, path)
        self.snapshot_readers[route_id] = replace(profile, archive=str(path))
        self.open_reader(identifier, route_id, f'{profile.label} · {path.name}')

    def delete_snapshot(self):
        identifier = self.selected()
        selection = self.snapshots.selection()
        if self.busy or identifier not in self.profiles or not selection:
            return
        index = int(selection[0])
        if index == 0:
            self.status.set('最新档案不能在这里删除；如需移除整个档案请用「删除档案」。')
            return
        path = self.snapshot_paths[index]
        profile = self.profiles[identifier]
        try:
            if path.resolve() == Path(profile.archive).resolve():
                self.status.set('所选快照与档案本体相同，不能删除。')
                return
        except OSError:
            pass
        if not messagebox.askyesno('删除快照', f'永久删除这个快照文件夹？此操作不可恢复：\n{path}', parent=self.window):
            return
        try:
            shutil.rmtree(path)
        except OSError as error:
            self.status.set(f'无法删除快照：{error}')
            return
        try:
            target = str(path.resolve())
            history = tuple(entry for entry in profile.previous_archives
                            if str(Path(entry).resolve()) != target)
        except OSError:
            history = profile.previous_archives
        self.persist(identifier, replace(profile, previous_archives=history))
        self.status.set('快照已删除，清单已更新。')

    def delete_archive(self):
        identifier = self.selected()
        if self.busy or identifier not in self.profiles:
            return
        profile = self.profiles[identifier]
        if not messagebox.askyesno(
                '删除档案',
                f'将「{profile.label}」从档案清单移除？\n\n'
                f'只移除记录，磁盘文件会保留在：\n{profile.archive}',
                parent=self.window):
            return
        profiles = {key: value for key, value in self.profiles.items() if key != identifier}
        active = self.active if self.active != identifier else next(iter(profiles), '')
        try:
            save_registry(CONFIG, profiles, active)
        except OSError as error:
            self.status.set(f'无法保存档案清单：{error}')
            return
        self.profiles, self.active = profiles, active
        self.refresh(self.active)
        self.status.set(f'已移除「{profile.label}」，磁盘文件仍保留在原位置。')

    def persist(self, identifier, profile=None, *, select=False):
        profiles = self.profiles.copy()
        if profile is not None:
            profiles[identifier] = profile
        active = identifier if select else self.active
        save_registry(CONFIG, profiles, active)
        self.profiles, self.active = profiles, active
        self.refresh(identifier if select else self.selected())

    def form(self, title):
        dialog = tk.Toplevel(self.window)
        dialog.title(title)
        dialog.configure(background=BG)
        dialog.transient(self.window)
        dialog.grab_set()
        frame = ttk.Frame(dialog, padding=16)
        frame.pack(fill='both', expand=True)
        frame.columnconfigure(1, weight=1)
        return dialog, frame

    def field(self, frame, row, title, value='', directory=False, on_choose=None):
        variable = tk.StringVar(master=frame, value=value)
        ttk.Label(frame, text=title).grid(row=row, column=0, sticky='w')
        ttk.Entry(frame, textvariable=variable, width=47).grid(row=row, column=1, padx=8, pady=5, sticky='ew')
        if directory:
            def choose():
                chosen = filedialog.askdirectory(parent=frame.winfo_toplevel(), title=title)
                if chosen:
                    variable.set(chosen)
                    if on_choose is not None:
                        on_choose()
            ttk.Button(frame, text='选择…', command=choose).grid(row=row, column=2)
        return variable

    def add_existing(self):
        dialog, frame = self.form('添加已有档案')
        folder = self.field(frame, 0, '备份或档案目录', directory=True, on_choose=lambda: scan())
        choices = ttk.Combobox(frame, state='readonly', width=47)
        ttk.Label(frame, text='选择解密快照').grid(row=1, column=0, sticky='w')
        choices.grid(row=1, column=1, sticky='ew', padx=8, pady=5)
        owner = self.field(frame, 2, '本人 wxid')
        name = self.field(frame, 3, '档案名称（可选）')
        media = self.field(frame, 4, '原始媒体目录（可选）', directory=True)
        status = tk.StringVar(master=dialog, value='可直接选备份保存目录，不必进入快照子目录。')
        ttk.Label(frame, textvariable=status, wraplength=485).grid(row=5, columnspan=3, sticky='w', pady=6)
        candidates = []
        scanned = None

        def existing(path):
            return next(((identifier, profile) for identifier, profile in self.profiles.items()
                         if Path(profile.archive).resolve() == path), None)

        def selected(event=None):
            index = choices.current()
            match = existing(candidates[index][0]) if index >= 0 else None
            owner.set(match[1].me if match else '')
            media.set(match[1].media if match else '')

        def scan():
            nonlocal scanned
            text = folder.get().strip()
            scanned = None
            candidates.clear()
            choices.set('')
            choices.configure(values=())
            try:
                root = Path(text).expanduser().resolve()
                if not text or not root.is_dir():
                    status.set('请选择一个存在的文件夹。')
                    return
                candidates.extend(find_archives(root))
            except (OSError, ValueError) as error:
                status.set(f'无法读取目录：{error}')
                return
            scanned = text
            if not candidates:
                status.set('未找到解密档案。原始微信目录请使用「导入原始目录」。')
                return
            choices.configure(values=[f'微信 {version}.x · {path.relative_to(root) if path != root else root.name}'
                                      for path, version in candidates])
            if len(candidates) == 1:
                choices.current(0)
                selected()
            status.set(f'找到 {len(candidates)} 份解密快照。请选择快照；新档案需填写本人 wxid。')

        def submit():
            if scanned != folder.get().strip():
                scan()
                return
            index = choices.current()
            if index < 0:
                status.set('请先选择一份解密快照。')
                return
            path, version = candidates[index]
            match = existing(path)
            wxid = owner.get().strip()
            if not match and not wxid:
                status.set('请填写该档案的本人 wxid（不是微信昵称）。')
                return
            try:
                if match:
                    self.persist(match[0], select=True)
                else:
                    profile = Archive(str(path), wxid, version, media=media.get().strip(), name=name.get().strip())
                    self.persist(uuid4().hex, profile, select=True)
            except OSError as error:
                status.set(f'无法保存档案：{error}')
                return
            self.status.set('已选中已有档案。' if match else '已添加档案。点击「打开档案」阅读。')
            dialog.destroy()

        choices.bind('<<ComboboxSelected>>', selected)
        ttk.Button(frame, text='查找快照', command=scan).grid(row=1, column=2)
        ttk.Button(frame, text='添加', command=submit, style='Accent.TButton').grid(row=6, column=1, sticky='e')
        self.window.wait_window(dialog)

    def add(self, importing):
        if self.busy:
            return
        if not importing:
            self.add_existing()
            return
        dialog, frame = self.form('导入原始目录')
        name = self.field(frame, 0, '档案名称（可选）')
        ttk.Label(frame, text='微信版本').grid(row=1, column=0, sticky='w')
        version = ttk.Combobox(frame, values=('3', '4'), state='readonly', width=6)
        version.grid(row=1, column=1, sticky='w', padx=8)
        version.set('4')
        source = self.field(frame, 2, '原始微信目录', directory=True)
        destination = self.field(frame, 3, '保存到此文件夹', directory=True)

        def submit():
            source_text, destination_text = source.get().strip(), destination.get().strip()
            if not source_text or not destination_text:
                messagebox.showwarning('信息不完整', '请选择原始微信目录和保存位置。', parent=dialog)
                return
            source_path = Path(source_text).expanduser().resolve()
            destination_path = Path(destination_text).expanduser().resolve()
            db_version = int(version.get())
            title = name.get().strip()
            if not source_path.is_dir() or not destination_path.is_dir():
                messagebox.showwarning('目录不存在', '请选择已存在的文件夹。', parent=dialog)
                return
            identifier = uuid4().hex
            target = destination_path / ('留痕-' + datetime.now().strftime('%Y%m%d-%H%M%S') + '-' + identifier[:8])

            def work():
                archive, owner, warnings = import_account(source_path, target, db_version)
                media_path = str(database_root(source_path, 3).parent) if db_version == 3 else ''
                return Archive(str(archive), owner, db_version, str(source_path), media_path, title), warnings

            self.run_job('import', identifier, work, '正在导入，请保持对应微信账号登录…')
            dialog.destroy()

        ttk.Button(frame, text='导入', command=submit, style='Accent.TButton').grid(row=5, column=1, sticky='e', pady=8)
        self.window.wait_window(dialog)

    def settings(self):
        identifier = self.selected()
        if self.busy or not identifier:
            return
        profile = self.profiles[identifier]
        dialog, frame = self.form('备份设置 · ' + profile.label)
        name = self.field(frame, 0, '档案名称', profile.name)
        source = self.field(frame, 1, '原始微信目录', profile.source, directory=True)
        folder = self.field(frame, 2, '备份保存位置', profile.backup_dir, directory=True)
        automatic = tk.BooleanVar(master=dialog, value=profile.automatic)
        ttk.Checkbutton(frame, text='启动器运行时，每 24 小时自动备份', variable=automatic).grid(row=3, column=1, sticky='w')
        ttk.Label(frame, text='需要对应账号已登录；备份会生成新副本，不删除旧快照。', wraplength=390).grid(row=4, columnspan=3, sticky='w', pady=8)

        def submit():
            raw, destination = source.get().strip(), folder.get().strip()
            if (automatic.get() and not (raw and destination)) or (destination and not raw):
                messagebox.showwarning('信息不完整', '备份需要同时设置原始微信目录和保存位置。', parent=dialog)
                return
            if any(path and not Path(path).is_dir() for path in (raw, destination)):
                messagebox.showwarning('目录不存在', '请选择已存在的文件夹。', parent=dialog)
                return
            changed = (raw, destination, automatic.get()) != (profile.source, profile.backup_dir, profile.automatic)
            configured = time() if changed and automatic.get() else profile.configured_at
            updated = replace(profile, name=name.get().strip(), source=raw, backup_dir=destination,
                              automatic=automatic.get(), configured_at=configured)
            try:
                self.persist(identifier, updated)
            except OSError as error:
                messagebox.showerror('无法保存设置', str(error), parent=dialog)
                return
            dialog.destroy()

        ttk.Button(frame, text='保存设置', command=submit, style='Accent.TButton').grid(row=5, column=1, sticky='e')
        self.window.wait_window(dialog)

    def focus_button_click(self):
        if self.busy:
            return
        if self.focus_job:
            self.stop_focus()
            return
        if not self.selected():
            self.status.set('请先点击选中一个用户，再配置单人同步。')
            return
        self.focus_settings()

    def focus_settings(self):
        identifier = self.selected()
        if not identifier:
            return
        profile = self.profiles[identifier]
        saved = None
        if profile.focus_config:
            try:
                saved = FocusConfig(**json.loads(profile.focus_config))
            except (ValueError, TypeError):
                saved = None
        dialog, frame = self.form('单人同步 · ' + profile.label)
        frame.columnconfigure(1, weight=1)
        kind_value = tk.StringVar(master=frame,
                                  value=KIND_LABELS.get(saved.kind if saved else 'private', '好友私聊'))
        ttk.Label(frame, text='关注类型').grid(row=0, column=0, sticky='w')
        ttk.Combobox(frame, textvariable=kind_value, state='readonly', width=20,
                     values=list(KIND_LABELS.values())).grid(row=0, column=1, sticky='w', padx=8, pady=5)
        conversation_var = tk.StringVar(master=frame, value=saved.conversation if saved else '')
        ttk.Label(frame, text='会话 wxid').grid(row=1, column=0, sticky='w')
        conversation = ttk.Combobox(frame, textvariable=conversation_var, width=47)
        conversation.grid(row=1, column=1, sticky='ew', padx=8, pady=5)
        member = self.field(frame, 2, '群成员 wxid', saved.member if saved else '')
        raw = self.field(frame, 3, '原始微信目录', saved.raw_dir if saved else profile.source, directory=True)
        workspace = self.field(frame, 4, '数据保存目录',
                               saved.workspace if saved else str(Path(profile.archive).parent / ('留痕-关注-' + profile.me)),
                               directory=True)
        interval_var = tk.StringVar(master=frame, value=str(saved.interval if saved else 30))
        ttk.Label(frame, text='同步间隔（秒）').grid(row=5, column=0, sticky='w')
        ttk.Entry(frame, textvariable=interval_var, width=8).grid(row=5, column=1, sticky='w', padx=8, pady=5)
        backfill = tk.BooleanVar(master=frame, value=saved.backfill if saved else True)
        ttk.Checkbutton(frame, text='首次同步回溯全部历史', variable=backfill).grid(row=6, column=1, sticky='w')
        auto_export = tk.BooleanVar(master=frame, value=saved.auto_export if saved else True)
        ttk.Checkbutton(frame, text='每次有新消息后自动更新训练 JSON', variable=auto_export).grid(row=7, column=1, sticky='w')
        status = tk.StringVar(master=frame, value='可从下拉列表选择会话（自动填入 wxid），或直接粘贴。')
        ttk.Label(frame, textvariable=status, wraplength=485).grid(row=8, columnspan=3, sticky='w', pady=6)

        def pick_session(event=None):
            match = re.search(r'（([^（）]+)）$', conversation_var.get())
            if match:
                conversation_var.set(match.group(1))

        try:
            with ChatStore(profile.archive, profile.me, profile.version) as store:
                names = [f'{s.name or s.username}（{s.username}）' for s in store.sessions()]
            conversation.configure(values=names)
            status.set(f'已读取 {len(names)} 个会话；同步期间请保持对应微信登录。')
        except Exception as error:
            status.set(f'读取会话列表失败（可直接粘贴 wxid）：{error}')
        conversation.bind('<<ComboboxSelected>>', pick_session)

        def build_config():
            kind = next(key for key, label in KIND_LABELS.items() if label == kind_value.get())
            try:
                interval = int(interval_var.get().strip())
            except ValueError:
                raise SyncError('同步间隔必须是整数秒。') from None
            return FocusConfig(kind=kind, conversation=conversation_var.get().strip(),
                               member=member.get().strip(), raw_dir=raw.get().strip(),
                               workspace=workspace.get().strip(), version=profile.version,
                               interval=interval, backfill=backfill.get(),
                               auto_export=auto_export.get(), me=profile.me)

        def start():
            try:
                config = build_config()
                config.validate()
            except SyncError as error:
                status.set(str(error))
                return
            self.persist(identifier, replace(profile,
                                             focus_config=json.dumps(asdict(config), ensure_ascii=False)))
            self.start_focus(config)
            self.status.set(f'单人同步已开始（{config.conversation}），进度显示在主窗口。')
            dialog.destroy()

        def export_now():
            target = workspace.get().strip()
            if not target:
                status.set('请先设置数据保存目录。')
                return
            status.set('正在导出训练 JSON…')

            def work():
                try:
                    count = export_training_json_file(target)
                    train_path, dev_path = export_training_dataset_files(target)
                    self.events.put(('focus-status', '',
                                     f'训练 JSON 导出完成：{count} 条消息。\n'
                                     f'训练集 {train_path}\n验证集 {dev_path}'))
                except Exception as error:
                    self.events.put(('focus-status', '', '导出失败：' + str(error)))

            threading.Thread(target=work, daemon=True).start()

        def view_now():
            target = workspace.get().strip()
            if not target:
                status.set('请先设置数据保存目录。')
                return
            status.set('正在生成消息查看页…')

            def work():
                try:
                    path = export_html_file(target, profile.label)
                    self.events.put(('focus-status', '', f'消息查看页已生成：{path}'))
                    webbrowser.open(path.as_uri())
                except Exception as error:
                    self.events.put(('focus-status', '', '生成失败：' + str(error)))

            threading.Thread(target=work, daemon=True).start()

        buttons = ttk.Frame(frame)
        buttons.grid(row=9, column=1, sticky='e', pady=8)
        ttk.Button(buttons, text='查看消息', command=view_now).pack(side='left', padx=(0, 6))
        ttk.Button(buttons, text='导出训练 JSON', command=export_now).pack(side='left', padx=(0, 6))
        ttk.Button(buttons, text='停止同步', command=self.stop_focus,
                   state='normal' if self.focus_job else 'disabled').pack(side='left', padx=(0, 6))
        ttk.Button(buttons, text='开始同步', command=start, style='Accent.TButton').pack(side='left')
        self.window.wait_window(dialog)

    def start_focus(self, config):
        stop = threading.Event()

        def run():
            try:
                run_loop(config, stop, lambda text: self.events.put(('focus-status', '', text)))
            finally:
                self.events.put(('focus-stopped', '', None))

        threading.Thread(target=run, daemon=True).start()
        self.focus_job = {'config': config, 'stop': stop}
        self._update_focus_button()

    def stop_focus(self):
        if self.focus_job:
            self.focus_job['stop'].set()
            self.status.set('正在停止单人同步…')

    def _update_focus_button(self):
        self.focus_button.configure(text='停止同步' if self.focus_job else '单人同步')

    def run_job(self, kind, identifier, work, status):
        self.busy = True
        self.status.set(status)
        self.update_snapshot_buttons()

        def run():
            try:
                self.events.put((kind, identifier, work()))
            except Exception as error:
                self.events.put(('job-error', identifier, str(error)))

        threading.Thread(target=run, daemon=True).start()

    def manual_backup(self):
        identifier = self.selected()
        if not identifier or self.busy:
            return
        profile = self.profiles[identifier]
        if not profile.source or not profile.backup_dir:
            self.settings()
            return
        self.start_backup(identifier, profile)

    def start_backup(self, identifier, profile):
        self.attempts[identifier] = time()
        self.run_job('backup', identifier, lambda: backup(profile, identifier), f'正在备份「{profile.label}」…')

    def tick(self):
        try:
            grabbed = self.window.grab_current()
        except KeyError:
            grabbed = 'popdown'  # Combobox 下拉列表弹出期间 grab_current 解析不到控件
        if not self.busy and grabbed is None:
            now = time()
            for identifier, profile in self.profiles.items():
                if due(profile, now, self.attempts.get(identifier)):
                    self.start_backup(identifier, profile)
                    break
        self.window.after(30000, self.tick)

    def archive_url(self, identifier):
        from urllib.parse import quote

        return self.address + 'archive/' + quote(identifier, safe='') + '/'

    def open_archive(self, identifier=None):
        identifier = identifier or self.selected()
        if not identifier or identifier not in self.profiles or self.busy:
            return
        self.open_reader(identifier, identifier, self.profiles[identifier].label)

    def open_reader(self, identifier, route_id, label):
        if self.address:
            if route_id == identifier:
                try:
                    self.persist(identifier, select=True)
                except OSError:
                    self.active = identifier
            webbrowser.open(self.archive_url(route_id))
            return
        self.status.set(f'正在打开「{label}」…')
        self.busy = True
        self.update_snapshot_buttons()

        def run():
            try:
                with socket.socket() as listener:
                    listener.bind(('127.0.0.1', 0))
                    port = listener.getsockname()[1]
                    app = create_archive_app(lambda: self.profiles, identifier,
                                             snapshots=lambda: {**snapshot_map(self.profiles), **self.snapshot_readers})
                    server = uvicorn.Server(uvicorn.Config(app, log_level='warning', access_log=False))
                    self.events.put(('reader', identifier, (server, threading.current_thread(), port, route_id, label)))
                    server.run(sockets=[listener])
                    self.events.put(('reader-stopped', identifier, server))
            except (Exception, SystemExit) as error:
                self.events.put(('job-error', identifier, str(error) or type(error).__name__))

        threading.Thread(target=run, daemon=True).start()

    def poll(self):
        while not self.events.empty():
            kind, identifier, value = self.events.get_nowait()
            if kind == 'reader':
                self.reader, self.reader_thread, port, route_id, label = value
                self.pending_reader = (identifier, port, route_id, label)
            elif kind == 'reader-stopped':
                if value is self.reader and (self.pending_reader is not None or self.address):
                    self.pending_reader, self.address = None, ''
                    self.busy = False
                    self.status.set('阅读器已停止。')
            elif kind == 'job-error':
                self.busy = False
                self.status.set('操作未完成：' + value)
            elif kind == 'focus-status':
                self.status.set(value)
                self.refresh_preview()
            elif kind == 'focus-stopped':
                self.focus_job = None
                self.status.set('单人同步已停止。')
                self._update_focus_button()
                self.refresh_preview()
            else:
                self.busy = False
                profile, warnings = value
                try:
                    self.persist(identifier, profile, select=kind == 'import')
                except OSError as error:
                    self.status.set(f'副本已生成，但档案清单未保存：{error}。副本：{profile.archive}')
                    continue
                count = f'（跳过 {len(warnings)} 个可选数据库）' if warnings else ''
                self.status.set(f'「{profile.label}」已保存{count}。点击「打开档案」读取最新副本。')
        if self.pending_reader and self.reader.started:
            identifier, port, route_id, label = self.pending_reader
            self.pending_reader = None
            self.address = f'http://127.0.0.1:{port}/'
            self.busy = False
            if route_id == identifier:
                try:
                    self.persist(identifier, select=True)
                except OSError:
                    self.active = identifier
            self.status.set(f'{label} · 请保持启动器打开')
            webbrowser.open(self.archive_url(route_id))
        self.update_snapshot_buttons()
        self.window.after(150, self.poll)

    def close(self):
        if self.busy:
            messagebox.showinfo('正在处理', '请等待当前操作结束。', parent=self.window)
            return
        if self.focus_job and not messagebox.askyesno(
                '单人同步运行中', '关闭启动器会停止单人同步。仍要退出？', parent=self.window):
            return
        if self.focus_job:
            self.focus_job['stop'].set()
        if self.reader:
            self.reader.should_exit = True
        self.window.destroy()
        if self.reader_thread:
            self.reader_thread.join(timeout=5)


def main():
    window = tk.Tk()
    launcher = Launcher(window)
    if hasattr(launcher, 'users'):
        window.mainloop()


if __name__ == '__main__':
    freeze_support()
    main()
