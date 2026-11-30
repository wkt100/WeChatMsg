import json
import shutil
import sqlite3
import sys
import tempfile
import threading
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from memotrace.core import db  # noqa: E402
from memotrace.core.focus import (FocusConfig, SyncError, _fingerprint, export_html_file,  # noqa: E402
                                  export_training_dataset_files, export_training_json_file,
                                  recent_messages, run_loop, sync_once)

ME = 'wxid_me'
FRIEND = 'wxid_friend'
GROUP = '12345@chatroom'

TABLE = db.msg_table(FRIEND)
GROUP_TABLE = db.msg_table(GROUP)

INSERT = ('(server_id, local_type, sort_seq, real_sender_id, create_time, status, '
          'upload_status, server_seq, origin_source, source, message_content) '
          'VALUES (?, 1, ?, ?, ?, 0, 0, 0, 0, NULL, ?)')


def make_shard(path, name2id, rows, table=TABLE):
    '''rows: (sort_seq, real_sender_id, create_time, content)；name2id 顺序即 rowid 顺序。'''
    conn = sqlite3.connect(path)
    conn.execute('CREATE TABLE Name2Id (user_name TEXT)')
    conn.executemany('INSERT INTO Name2Id(user_name) VALUES (?)', [(n,) for n in name2id])
    conn.execute(
        'CREATE TABLE ' + table + ' (local_id INTEGER PRIMARY KEY AUTOINCREMENT, server_id INTEGER, '
        'local_type INTEGER, sort_seq INTEGER, real_sender_id INTEGER, create_time INTEGER, status INTEGER, '
        'upload_status INTEGER, server_seq INTEGER, origin_source INTEGER, source BLOB, '
        'message_content BLOB, compress_content BLOB, packed_info_data BLOB)')
    conn.executemany('INSERT INTO ' + table + ' ' + INSERT,
                     [(1000 + seq, seq, sender, stamp, text) for seq, sender, stamp, text in rows])
    conn.commit()
    conn.close()


def add_rows(path, rows, table=TABLE):
    conn = sqlite3.connect(path)
    conn.executemany('INSERT INTO ' + table + ' ' + INSERT,
                     [(1000 + seq, seq, sender, stamp, text) for seq, sender, stamp, text in rows])
    conn.commit()
    conn.close()


def copy_decrypt(key, source, target, version):
    shutil.copyfile(source, target)
    return True


def make_v3_contacts(path, names):
    conn = sqlite3.connect(path)
    conn.execute('CREATE TABLE Contact (UserName TEXT, Alias TEXT, Type INTEGER, Remark TEXT, '
                  'NickName TEXT, SmallHeadImgUrl TEXT, BigHeadImgUrl TEXT)')
    conn.executemany('INSERT INTO Contact(UserName, NickName) VALUES (?, ?)',
                     [(name, name) for name in names])
    conn.commit()
    conn.close()


def make_v3_shard(path, name2id, rows):
    '''微信 3.x 分片：Name2ID 存会话，MSG 表按 TalkerId 关联。'''
    conn = sqlite3.connect(path)
    conn.execute('CREATE TABLE Name2ID (UsrName TEXT)')
    conn.executemany('INSERT INTO Name2ID(UsrName) VALUES (?)', [(n,) for n in name2id])
    conn.execute(
        'CREATE TABLE MSG (localId INTEGER PRIMARY KEY AUTOINCREMENT, MsgSvrID INTEGER, Type INTEGER, '
        'SubType INTEGER, Sequence INTEGER, IsSender INTEGER, StrTalker TEXT, TalkerId INTEGER, '
        'CreateTime INTEGER, Status INTEGER, StrContent TEXT, CompressContent BLOB, BytesExtra BLOB)')
    conn.executemany(
        'INSERT INTO MSG (MsgSvrID, Type, SubType, Sequence, IsSender, StrTalker, TalkerId, CreateTime, '
        'Status, StrContent) VALUES (?, 1, 0, ?, ?, ?, ?, ?, 0, ?)',
        [(1000 + seq, seq, sender, talker, talker_id, stamp, text)
         for seq, sender, talker, talker_id, stamp, text in rows])
    conn.commit()
    conn.close()


def jsonl_messages(workspace):
    return [json.loads(line) for line in
            (Path(workspace) / 'messages.jsonl').read_text(encoding='utf-8').splitlines() if line]


class FocusTestCase(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.raw = self.root / 'db_storage'
        (self.raw / 'message').mkdir(parents=True)

    def config(self, **kwargs):
        defaults = dict(kind='private', conversation=FRIEND, member='', raw_dir=str(self.raw),
                        workspace=str(self.root / '关注'), version=4, interval=30,
                        backfill=True, auto_export=True, me=ME)
        defaults.update(kwargs)
        return FocusConfig(**defaults)


class SyncTest(FocusTestCase):
    def test_backfill_then_increment(self):
        shard = self.raw / 'message' / 'message_0.db'
        make_shard(shard, [ME, FRIEND], [(1, 2, 10, '问题一'), (2, 1, 20, '回答一')])
        config = self.config()
        self.assertEqual(sync_once(config, key='', me=ME, decrypt=copy_decrypt), (2, 2))
        self.assertEqual([m['text'] for m in jsonl_messages(config.workspace)], ['问题一', '回答一'])
        state = json.loads((Path(config.workspace) / 'state.json').read_text(encoding='utf-8'))
        self.assertEqual(state['watermark'], 2)
        add_rows(shard, [(3, 2, 30, '问题二'), (4, 1, 40, '回答二')])
        self.assertEqual(sync_once(config, key='', me=ME, decrypt=copy_decrypt), (2, 4))
        self.assertEqual([m['text'] for m in jsonl_messages(config.workspace)],
                         ['问题一', '回答一', '问题二', '回答二'])
        state = json.loads((Path(config.workspace) / 'state.json').read_text(encoding='utf-8'))
        self.assertEqual(state['watermark'], 4)

    def test_no_backfill_only_collects_new_messages(self):
        shard = self.raw / 'message' / 'message_0.db'
        make_shard(shard, [ME, FRIEND], [(1, 2, 10, '旧消息')])
        config = self.config(backfill=False)
        self.assertEqual(sync_once(config, key='', me=ME, decrypt=copy_decrypt), (0, 0))
        self.assertFalse((Path(config.workspace) / 'messages.jsonl').exists())
        add_rows(shard, [(2, 2, 30, '新消息')])
        self.assertEqual(sync_once(config, key='', me=ME, decrypt=copy_decrypt), (1, 1))
        self.assertEqual([m['text'] for m in jsonl_messages(config.workspace)], ['新消息'])
        state = json.loads((Path(config.workspace) / 'state.json').read_text(encoding='utf-8'))
        self.assertEqual(state['watermark'], 2)

    def test_group_member_filter_keeps_watermark_moving(self):
        shard = self.raw / 'message' / 'message_0.db'
        make_shard(shard, [ME, 'wxid_a', 'wxid_b'],
                   [(1, 2, 10, '甲的发言'), (2, 3, 20, '乙的发言'), (3, 1, 30, '我的发言')],
                   table=GROUP_TABLE)
        config = self.config(kind='group_member', conversation=GROUP, member='wxid_a')
        self.assertEqual(sync_once(config, key='', me=ME, decrypt=copy_decrypt), (1, 1))
        lines = jsonl_messages(config.workspace)
        self.assertEqual([m['sender'] for m in lines], ['wxid_a'])
        state = json.loads((Path(config.workspace) / 'state.json').read_text(encoding='utf-8'))
        self.assertEqual(state['watermark'], 3)  # 未选中的发言同样推进水位线，避免重复扫描

    def test_workspace_rejects_a_second_target(self):
        shard = self.raw / 'message' / 'message_0.db'
        make_shard(shard, [ME, FRIEND], [(1, 2, 10, '你好')])
        config = self.config()
        sync_once(config, key='', me=ME, decrypt=copy_decrypt)
        other = self.config(conversation='wxid_other', workspace=config.workspace)
        with self.assertRaises(SyncError):
            sync_once(other, key='', me=ME, decrypt=copy_decrypt)

    def test_missing_shard_is_reported(self):
        config = self.config()
        with self.assertRaises(SyncError):
            sync_once(config, key='', me=ME, decrypt=copy_decrypt)


class V3SyncTest(FocusTestCase):
    '''微信 3.x：新消息先写进 -wal，指纹必须把 -wal 一起算进去，否则永远判定"没有变化"。'''

    def setUp(self):
        super().setUp()
        self.msg_dir = self.root / 'Msg'
        (self.msg_dir / 'Multi').mkdir(parents=True)
        make_v3_contacts(self.msg_dir / 'MicroMsg.db', [ME, FRIEND])
        self.shard = self.msg_dir / 'Multi' / 'MSG0.db'
        make_v3_shard(self.shard, [ME, FRIEND], [(1, 0, FRIEND, 2, 10, '你好')])

    def config(self, **kwargs):
        return super().config(version=3, raw_dir=str(self.msg_dir), **kwargs)

    def test_v3_shard_is_read(self):
        config = self.config()
        self.assertEqual(sync_once(config, key='', me=ME, decrypt=copy_decrypt), (1, 1))
        self.assertEqual([m['text'] for m in jsonl_messages(config.workspace)], ['你好'])

    def test_wal_only_change_triggers_redecrypt(self):
        calls = []

        def decrypt(key, source, target, version):
            calls.append(source.name)
            return copy_decrypt(key, source, target, version)

        config = self.config()
        self.assertEqual(sync_once(config, key='', me=ME, decrypt=decrypt), (1, 1))
        self.assertEqual(len(calls), 2)  # MicroMsg.db 与 MSG0.db
        self.assertEqual(sync_once(config, key='', me=ME, decrypt=decrypt), (0, 1))
        self.assertEqual(len(calls), 2)  # 什么都没变，不重复解密
        wal = self.shard.with_name(self.shard.name + '-wal')
        wal.write_bytes(b'\x00' * 32)
        self.assertEqual(sync_once(config, key='', me=ME, decrypt=decrypt), (0, 1))
        self.assertEqual(len(calls), 3)  # 只有 -wal 变化也必须重新解密


class ExportTest(FocusTestCase):
    def test_training_json_matches_chatglm3_format(self):
        shard = self.raw / 'message' / 'message_0.db'
        make_shard(shard, [ME, FRIEND], [(1, 2, 10, '问题一'), (2, 1, 20, '回答一')])
        config = self.config()
        sync_once(config, key='', me=ME, decrypt=copy_decrypt)
        count = export_training_json_file(config.workspace)
        self.assertEqual(count, 2)
        data = json.loads((Path(config.workspace) / '训练数据.json').read_text(encoding='utf-8'))
        self.assertEqual(data, [{'conversations': [{'role': 'user', 'content': '问题一'},
                                                   {'role': 'assistant', 'content': '回答一'}]}])

    def test_export_without_data_is_empty_list(self):
        config = self.config()
        self.assertEqual(export_training_json_file(config.workspace), 0)
        self.assertEqual(json.loads((Path(config.workspace) / '训练数据.json').read_text(encoding='utf-8')), [])

    def test_html_export_contains_messages(self):
        shard = self.raw / 'message' / 'message_0.db'
        make_shard(shard, [ME, FRIEND], [(1, 2, 10, '问题一'), (2, 1, 20, '回答一')])
        config = self.config()
        sync_once(config, key='', me=ME, decrypt=copy_decrypt)
        path = export_html_file(config.workspace, '好友')
        html = path.read_text(encoding='utf-8')
        self.assertEqual(path.name, '消息查看.html')
        self.assertIn('问题一', html)
        self.assertIn('回答一', html)
        self.assertIn('好友', html)


class TrainingDatasetTest(FocusTestCase):
    def _sync(self, rows):
        shard = self.raw / 'message' / 'message_0.db'
        make_shard(shard, [ME, FRIEND], rows)
        config = self.config()
        sync_once(config, key='', me=ME, decrypt=copy_decrypt)
        return config

    def test_train_and_dev_files_follow_chatglm3_layout(self):
        rows = [(1, 2, 10, '问题一'), (2, 1, 20, '回答一'),
                (3, 2, 300, '问题二'), (4, 1, 310, '回答二'),
                (5, 2, 600, '问题三'), (6, 1, 610, '回答三')]
        config = self._sync(rows)
        train_path, dev_path = export_training_dataset_files(config.workspace)
        self.assertEqual(train_path.name, 'train.json')
        self.assertEqual(dev_path.name, 'dev.json')
        train = json.loads(train_path.read_text(encoding='utf-8'))
        dev = json.loads(dev_path.read_text(encoding='utf-8'))
        self.assertEqual(len(train), 2)
        self.assertEqual(len(dev), 1)
        for example in train + dev:
            self.assertEqual(list(example), ['conversations'])
            roles = [turn['role'] for turn in example['conversations']]
            self.assertEqual(roles[0], 'user')
            self.assertIn('assistant', roles)

    def test_single_sample_is_shared_by_train_and_dev(self):
        config = self._sync([(1, 2, 10, '问题一'), (2, 1, 20, '回答一')])
        train_path, dev_path = export_training_dataset_files(config.workspace)
        train = json.loads(train_path.read_text(encoding='utf-8'))
        dev = json.loads(dev_path.read_text(encoding='utf-8'))
        self.assertEqual(train, dev)
        self.assertEqual(len(train), 1)

    def test_empty_workspace_writes_empty_dataset(self):
        config = self.config()
        train_path, dev_path = export_training_dataset_files(config.workspace)
        self.assertEqual(json.loads(train_path.read_text(encoding='utf-8')), [])
        self.assertEqual(json.loads(dev_path.read_text(encoding='utf-8')), [])


class RecentMessagesTest(FocusTestCase):
    def test_reads_latest_messages_in_order(self):
        shard = self.raw / 'message' / 'message_0.db'
        make_shard(shard, [ME, FRIEND], [(1, 2, 10, '问题一'), (2, 1, 20, '回答一')])
        config = self.config()
        sync_once(config, key='', me=ME, decrypt=copy_decrypt)
        messages = recent_messages(config.workspace)
        self.assertEqual([m.text for m in messages], ['问题一', '回答一'])
        self.assertFalse(messages[0].is_sender)
        self.assertTrue(messages[1].is_sender)

    def test_limit_keeps_newest_messages(self):
        shard = self.raw / 'message' / 'message_0.db'
        make_shard(shard, [ME, FRIEND], [(1, 2, 10, '问题一'), (2, 1, 20, '回答一'),
                                         (3, 2, 30, '问题二'), (4, 1, 40, '回答二')])
        config = self.config()
        sync_once(config, key='', me=ME, decrypt=copy_decrypt)
        messages = recent_messages(config.workspace, limit=2)
        self.assertEqual([m.text for m in messages], ['问题二', '回答二'])

    def test_missing_workspace_returns_empty(self):
        self.assertEqual(recent_messages(self.raw / 'nope'), [])


class ValidationTest(FocusTestCase):
    def test_group_member_requires_member_wxid(self):
        with self.assertRaises(SyncError):
            self.config(kind='group_member', conversation=GROUP).validate()

    def test_group_member_requires_group_conversation(self):
        with self.assertRaises(SyncError):
            self.config(kind='group_member', conversation=FRIEND, member='wxid_a').validate()

    def test_interval_must_be_at_least_five(self):
        with self.assertRaises(SyncError):
            self.config(interval=1).validate()


class RunLoopTest(FocusTestCase):
    def test_loop_syncs_exports_and_stops(self):
        shard = self.raw / 'message' / 'message_0.db'
        make_shard(shard, [ME, FRIEND], [(1, 2, 10, '问题一'), (2, 1, 20, '回答一')])
        config = self.config()
        stop = threading.Event()
        texts = []

        def report(text):
            texts.append(text)
            if '累计' in text:
                stop.set()

        worker = threading.Thread(
            target=run_loop, args=(config, stop, report),
            kwargs={'decrypt': copy_decrypt, 'detect': lambda cfg: (ME, 'key')}, daemon=True)
        worker.start()
        worker.join(timeout=10)
        self.assertFalse(worker.is_alive())
        self.assertTrue(any('同步完成' in text for text in texts))
        self.assertEqual(len(jsonl_messages(config.workspace)), 2)
        self.assertTrue((Path(config.workspace) / '训练数据.json').is_file())
        self.assertTrue((Path(config.workspace) / 'config.json').is_file())


if __name__ == '__main__':
    unittest.main()
