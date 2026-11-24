import sqlite3
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from memotrace.core import db  # noqa: E402

USER = 'wxid_test'
TABLE = db.msg_table(USER)


def make_shard(path, sort_seqs):
    conn = sqlite3.connect(path)
    conn.execute('CREATE TABLE Name2Id (user_name TEXT)')
    conn.execute('INSERT INTO Name2Id(user_name) VALUES (?)', (USER,))
    conn.execute(
        'CREATE TABLE ' + TABLE + ' (local_id INTEGER PRIMARY KEY AUTOINCREMENT, server_id INTEGER, '
        'local_type INTEGER, sort_seq INTEGER, real_sender_id INTEGER, create_time INTEGER, status INTEGER, '
        'upload_status INTEGER, server_seq INTEGER, origin_source INTEGER, source BLOB, '
        'message_content BLOB, compress_content BLOB, packed_info_data BLOB)')
    for seq in sort_seqs:
        conn.execute(
            'INSERT INTO ' + TABLE + ' (server_id, local_type, sort_seq, real_sender_id, create_time, status, '
            'upload_status, server_seq, origin_source, source, message_content) '
            'VALUES (?, 1, ?, 1, ?, 0, 0, 0, 0, NULL, ?)',
            (1000 + seq, seq, seq * 10, 'm%d' % seq))
    conn.commit()
    conn.close()


class ShardDiscoveryTest(unittest.TestCase):
    def test_exact_names_and_numeric_order(self):
        with tempfile.TemporaryDirectory() as d:
            for name in ['message_0.db', 'message_1.db', 'message_10.db', 'message_fts.db',
                         'message_resource.db', 'biz_message_0.db']:
                (Path(d) / name).touch()
            names = [p.name for p in db.find_shards(d, 'message')]
            self.assertEqual(names, ['message_0.db', 'message_1.db', 'message_10.db'])


class MessageShardsTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        make_shard(Path(tmp.name) / 'message_0.db', [1, 3, 5, 7])
        make_shard(Path(tmp.name) / 'message_1.db', [2, 4, 6, 8])
        self.shards = db.MessageShards(tmp.name)
        self.addCleanup(self.shards.close)

    def seqs(self, rows):
        return [r['sort_seq'] for r in rows]

    def test_merge_order_across_shards(self):
        self.assertEqual(self.seqs(self.shards.iter_messages(USER)), [1, 2, 3, 4, 5, 6, 7, 8])

    def test_time_range_is_closed_interval(self):
        rows = self.shards.iter_messages(USER, start=20, end=60)
        self.assertEqual(self.seqs(rows), [2, 3, 4, 5, 6])

    def test_page_latest(self):
        self.assertEqual(self.seqs(self.shards.page_before(USER, None, 3)), [8, 7, 6])

    def test_page_with_cursor(self):
        self.assertEqual(self.seqs(self.shards.page_before(USER, 6, 3)), [5, 4, 3])
        self.assertEqual(self.seqs(self.shards.page_before(USER, 2, 5)), [1])
        self.assertEqual(self.shards.page_before(USER, 1, 5), [])

    def test_find_by_server_id(self):
        row = self.shards.find_by_server_id(USER, 1004)
        self.assertEqual(row['sort_seq'], 4)
        self.assertEqual(row['sender_username'], USER)
        self.assertIsNone(self.shards.find_by_server_id(USER, 9999))

    def test_seek_time(self):
        self.assertEqual(self.shards.seek_time(USER, 35), 4)  # create_time=seq*10，首个不早于 35 的是 seq 4
        self.assertEqual(self.shards.seek_time(USER, 0), 1)
        self.assertEqual(self.shards.seek_time(USER, 10 ** 9), 8)  # 超出范围取最新
        self.assertIsNone(self.shards.seek_time('nobody', 5))

    def test_unknown_user_is_empty(self):
        self.assertEqual(list(self.shards.iter_messages('nobody')), [])
        self.assertEqual(self.shards.page_before('nobody'), [])

    def test_connection_is_read_only(self):
        with self.assertRaises(sqlite3.OperationalError):
            self.shards._conns[0].execute('DELETE FROM ' + TABLE)


if __name__ == '__main__':
    unittest.main()
