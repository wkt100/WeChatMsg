import sqlite3
import sys
import tempfile
import unittest
from contextlib import closing
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from memotrace.core import v3  # noqa: E402
from memotrace.core.models import MsgType, RawMessage  # noqa: E402
from memotrace.core.store import ChatStore  # noqa: E402
from memotrace.core.v3_content import decode_v3_xml, group_sender, lz4_block  # noqa: E402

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


def sender_extra(name: str, *, kind: int = 1) -> bytes:
    # 根据 msg.proto 的字段号构造小型独立夹具，不调用被测的描述符构建函数。
    value = name.encode('utf-8')
    item = bytes((8, kind, 18, len(value))) + value
    return bytes((26, len(item))) + item


class V3ContentTest(unittest.TestCase):
    def test_bytes_extra_uses_only_sender_entries(self):
        self.assertEqual(group_sender(sender_extra('wxid_group:123:1') + sender_extra('not_sender', kind=2)),
                         'wxid_group')
        self.assertEqual(group_sender(sender_extra('member_alias')), 'member_alias')
        for bad in (None, b'\x1a\x04\x08', sender_extra('dir/file'), sender_extra('member', kind=2)):
            self.assertEqual(group_sender(bad), '')

    def test_xml_cleanup_and_invalid_input(self):
        self.assertEqual(decode_v3_xml('<msg>你好\x01&#x01;</msg>\x00'), '<msg>你好</msg>'.encode())
        for bad in (None, 123, b'', b'not XML', b'\xf0\xff'):
            self.assertIsNone(decode_v3_xml(bad))

    @unittest.skipIf(lz4_block is None, '需要 lz4')
    def test_xml_accepts_raw_and_size_prefixed_lz4(self):
        xml = '<msg>压缩正文</msg>'.encode()
        for has_size in (False, True):
            self.assertEqual(decode_v3_xml(lz4_block.compress(xml + b'\x00', store_size=has_size)), xml)

    def test_group_sender_and_prefix_are_resolved_in_history(self):
        with tempfile.TemporaryDirectory() as d:
            shard = Path(d) / 'MSG0.db'
            make_shard(shard, [
                (1, 101, 1, 0, 0, 10, 10000, ROOM, 'wxid_other:\n大家好'),
                (2, 102, 1, 0, 1, 20, 20000, ROOM, '本人回复'),
                (3, 103, 1, 0, 0, 30, 30000, ROOM, '元数据损坏'),
            ])
            with closing(sqlite3.connect(shard)) as conn, conn:
                conn.execute('ALTER TABLE MSG ADD COLUMN BytesExtra BLOB')
                conn.executemany('UPDATE MSG SET BytesExtra = ? WHERE localId = ?', [
                    (sender_extra('wxid_other:123:1'), 1), (sender_extra('wxid_other'), 2), (b'\x1a\xff', 3),
                ])
            with ChatStore(d, 'wxid_me', version=3) as store:
                messages = store.history(ROOM, limit=10).messages
                self.assertEqual([(m.sender, m.is_sender, m.text) for m in messages], [
                    ('wxid_other', False, '大家好'), ('wxid_me', True, '本人回复'), ('', False, '元数据损坏'),
                ])
            with ChatStore(d, '', version=3) as store:
                self.assertFalse(store.history(ROOM, limit=1).messages[0].is_sender)

    @unittest.skipIf(lz4_block is None, '需要 lz4')
    def test_compressed_and_fallback_content_through_store(self):
        plain_xml = '<msg><appmsg><title>未压缩标题</title></appmsg></msg>'
        link_xml = '<msg><appmsg><title>压缩标题</title><des>详情</des></appmsg></msg>'.encode()
        text_xml = '<msg><appmsg><title>应用文字</title></appmsg></msg>'.encode()
        with tempfile.TemporaryDirectory() as d:
            shard = Path(d) / 'MSG0.db'
            make_shard(shard, [
                (1, 101, 49, 5, 0, 10, 10000, TALKER, ''),
                (2, 102, 49, 5, 0, 20, 20000, TALKER, plain_xml),
                (3, 103, 49, 1, 0, 30, 30000, TALKER, ''),
                (4, 104, 10000, 4, 1, 40, 40000, TALKER, '拍了拍好友'),
            ])
            with closing(sqlite3.connect(shard)) as conn, conn:
                conn.executemany('UPDATE MSG SET CompressContent = ? WHERE localId = ?', [
                    (lz4_block.compress(link_xml, store_size=False), 1), (b'invalid', 2),
                    (lz4_block.compress(text_xml), 3),
                ])
            with ChatStore(d, 'wxid_me', version=3) as store:
                messages = list(store.iter_parsed(TALKER))
                self.assertEqual((messages[0].kind, messages[0].data['title']), ('link', '压缩标题'))
                self.assertEqual(messages[0].data['desc'], '详情')
                self.assertEqual(messages[1].data['title'], '未压缩标题')
                self.assertEqual((messages[2].kind, messages[2].text), ('text', '应用文字'))
                self.assertEqual((messages[3].kind, messages[3].text), ('pat', '拍了拍好友'))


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
                exported = client.get(f'/api/conversations/{TALKER}/export/json')
                self.assertEqual(exported.status_code, 200)
                self.assertEqual(exported.json(), [{'conversations': [
                    {'role': 'user', 'content': 'hello'}, {'role': 'assistant', 'content': 'world'},
                ]}])
