import sqlite3
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from memotrace.core import v3  # noqa: E402
from memotrace.core.models import MsgType, RawMessage  # noqa: E402

TALKER = 'wxid_friend'
ROOM = '1@chatroom'


def make_shard(path, rows, names=None):
    '''rows: (localId, svr, type, subtype, is_sender, create_time, sequence, talker, content)
    names: Name2ID 中会话名的顺序，rowid 从 1 开始；缺省时按 rows 里出现的顺序。'''
    names = list(names) if names else []
    for r in rows:
        if r[7] not in names:
            names.append(r[7])
    c = sqlite3.connect(path)
    c.execute('CREATE TABLE Name2ID (UsrName TEXT)')
    c.executemany('INSERT INTO Name2ID(UsrName) VALUES (?)', [(n,) for n in names])
    c.execute('CREATE TABLE MSG (localId INTEGER, TalkerId INTEGER, MsgSvrID INTEGER, Type INTEGER, SubType INTEGER, '
              'IsSender INTEGER, CreateTime INTEGER, Sequence INTEGER, Status INTEGER, StrTalker TEXT, '
              'StrContent TEXT, CompressContent BLOB)')
    for r in rows:
        c.execute('INSERT INTO MSG VALUES (?,?,?,?,?,?,?,?,2,?,?,NULL)',
                  (r[0], names.index(r[7]) + 1) + tuple(r[1:]))
    c.commit()
    c.close()


class V3Test(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        d = Path(tmp.name)
        (d / 'MSG.db').touch()  # 不带数字，不是消息分片
        (d / 'MSG0.db-wal').touch()
        make_shard(d / 'MSG0.db', [
            (1, 101, 1, 0, 0, 30, 30000, TALKER, 'c'),
            (2, 102, 1, 0, 1, 40, 40000, TALKER, 'd'),
            (3, 103, 49, 6, 0, 50, 50000, TALKER, 'file'),
            (4, 104, 1, 0, 0, 60, 60000, ROOM, 'room'),
        ], names=[ROOM, TALKER])  # 这里 TALKER 的 rowid 是 2
        make_shard(d / 'MSG1.db', [
            (1, 201, 1, 0, 0, 10, 10000, TALKER, 'a'),
            (2, 202, 1, 0, 1, 20, 20000, TALKER, 'b'),
            (3, 203, 1, 0, 0, 20, 20000, TALKER, 'tie'),  # 与上一条同毫秒
            (4, 204, 49, 57, 1, 25, 25000, TALKER, 'quote'),
        ])  # 这里 TALKER 的 rowid 是 1，与 MSG0 不同
        self.d = d
        self.shards = v3.MessageShardsV3(d, 'wxid_me')
        self.addCleanup(self.shards.close)

    def texts(self, rows):
        return [r['message_content'] for r in rows]

    def test_shard_discovery(self):
        self.assertEqual([p.name for p in v3.find_v3_shards(self.d)], ['MSG0.db', 'MSG1.db'])

    def test_merge_order_and_tie_break(self):
        rows = list(self.shards.iter_messages(TALKER))
        self.assertEqual(self.texts(rows), ['a', 'b', 'tie', 'quote', 'c', 'd', 'file'])
        self.assertEqual([r['sort_seq'] for r in rows][:2], [10000, 20000])

    def test_time_range_closed(self):
        self.assertEqual(self.texts(self.shards.iter_messages(TALKER, 20, 40)), ['b', 'tie', 'quote', 'c', 'd'])

    def test_sender_mapping(self):
        by_text = {r['message_content']: r for r in self.shards.iter_messages(TALKER)}
        self.assertEqual(by_text['b']['sender_username'], 'wxid_me')
        self.assertEqual(by_text['a']['sender_username'], TALKER)
        room = list(self.shards.iter_messages(ROOM))[0]
        self.assertEqual(room['sender_username'], '')  # 群聊发送者暂不解析
        raw = RawMessage.from_row(by_text['b'], TALKER, 'wxid_me')
        self.assertTrue(raw.is_sender)

    def test_app_subtype_mapping(self):
        by_text = {r['message_content']: r for r in self.shards.iter_messages(TALKER)}
        self.assertEqual(by_text['file']['local_type'], MsgType.FILE)
        self.assertEqual(by_text['quote']['local_type'], MsgType.QUOTE)
        self.assertEqual(by_text['a']['local_type'], MsgType.TEXT)

    def test_pages_both_directions(self):
        self.assertEqual(self.texts(self.shards.page_before(TALKER, None, 3)), ['file', 'd', 'c'])
        self.assertEqual(self.texts(self.shards.page_before(TALKER, 30000, 3)), ['quote', 'tie', 'b'])
        self.assertEqual(self.texts(self.shards.page_after(TALKER, 20000, 3)), ['quote', 'c', 'd'])
        self.assertEqual(self.shards.page_after(TALKER, 50000, 3), [])

    def test_seek_and_find(self):
        self.assertEqual(self.shards.seek_time(TALKER, 35), 40000)
        self.assertEqual(self.shards.seek_time(TALKER, 10 ** 9), 50000)
        self.assertIsNone(self.shards.seek_time('nobody', 1))
        self.assertEqual(self.shards.find_by_server_id(TALKER, 202)['message_content'], 'b')
        self.assertIsNone(self.shards.find_by_server_id(TALKER, 999))
        self.assertIsNone(self.shards.find_by_server_id(ROOM, 101))  # 会话不匹配


if __name__ == '__main__':
    unittest.main()


class V3ContactSessionTest(unittest.TestCase):
    def test_contacts_and_sessions(self):
        with tempfile.TemporaryDirectory() as d:
            p = Path(d) / 'MicroMsg.db'
            c = sqlite3.connect(p)
            c.execute('CREATE TABLE Contact (UserName TEXT, Alias TEXT, Type INTEGER, Remark TEXT, NickName TEXT, '
                      'SmallHeadImgUrl TEXT, BigHeadImgUrl TEXT)')
            c.executemany('INSERT INTO Contact VALUES (?,?,?,?,?,?,?)', [
                ('wxid_a', 'al', 3, '小艾', 'Alice', 'http://s', 'http://b'),
                ('wxid_b', '', 3, '', 'Bob', None, 'http://bb'),
                ('wxid_c', 'carol', 3, None, None, None, None),
                ('', 'x', 3, 'x', 'x', 'x', 'x'),
            ])
            c.execute('CREATE TABLE Session (strUsrName TEXT, nOrder INTEGER, nUnReadCount INTEGER, strContent TEXT, nTime INTEGER)')
            c.executemany('INSERT INTO Session VALUES (?,?,?,?,?)', [
                ('wxid_a', 1, 2, 'hi', 100), ('1@chatroom', 3, 0, None, 300), ('wxid_b', 2, 1, 'yo', 200), ('', 9, 0, 'x', 1),
            ])
            c.commit()
            c.close()
            book = v3.load_contacts_v3(p)
            self.assertEqual(len(book), 3)
            self.assertEqual([book.display_name(n) for n in ('wxid_a', 'wxid_b', 'wxid_c')], ['小艾', 'Bob', 'carol'])
            self.assertEqual(book.get('wxid_a').avatar_url, 'http://s')
            self.assertEqual(book.get('wxid_b').avatar_url, 'http://bb')
            sessions = v3.load_sessions_v3(p, book)
            self.assertEqual([s.username for s in sessions], ['1@chatroom', 'wxid_b', 'wxid_a'])
            self.assertEqual((sessions[0].is_group, sessions[0].summary), (True, ''))
            self.assertEqual((sessions[2].name, sessions[2].unread), ('小艾', 2))
            self.assertEqual(len(v3.load_contacts_v3(Path(d) / 'nope.db')), 0)
            self.assertEqual(v3.load_sessions_v3(Path(d) / 'nope.db', book), [])


class V3ServerTest(unittest.TestCase):
    def test_v3_app_serves_sessions_and_messages(self):
        from fastapi.testclient import TestClient
        from memotrace.server.app import create_app
        with tempfile.TemporaryDirectory() as d:
            d = Path(d)
            make_shard(d / 'MSG0.db', [
                (1, 101, 1, 0, 0, 10, 10000, TALKER, 'hello'),
                (2, 102, 1, 0, 1, 20, 20000, TALKER, 'world'),
            ])
            c = sqlite3.connect(d / 'MicroMsg.db')
            c.execute('CREATE TABLE Contact (UserName TEXT, Alias TEXT, Type INTEGER, Remark TEXT, NickName TEXT, '
                      'SmallHeadImgUrl TEXT, BigHeadImgUrl TEXT)')
            c.execute("INSERT INTO Contact VALUES ('wxid_friend', '', 3, '小友', '', NULL, NULL)")
            c.execute('CREATE TABLE Session (strUsrName TEXT, nOrder INTEGER, nUnReadCount INTEGER, strContent TEXT, nTime INTEGER)')
            c.execute("INSERT INTO Session VALUES ('wxid_friend', 1, 0, 'world', 20)")
            c.commit()
            c.close()
            with TestClient(create_app(d, 'wxid_me', version=3)) as client:
                convs = client.get('/api/conversations').json()
                self.assertEqual([(x['username'], x['name']) for x in convs], [(TALKER, '小友')])
                res = client.get('/api/conversations/%s/messages' % TALKER, params={'limit': 5}).json()
                self.assertEqual([m['text'] for m in res['messages']], ['hello', 'world'])
                self.assertEqual([m['is_sender'] for m in res['messages']], [False, True])
                hits = client.get('/api/conversations/%s/search' % TALKER, params={'q': 'wor'}).json()['hits']
                self.assertEqual([h['sort_seq'] for h in hits], [20000])
                self.assertEqual(client.get('/api/voice/%s/102' % TALKER).status_code, 404)
