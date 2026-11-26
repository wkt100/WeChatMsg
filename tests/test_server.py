import sqlite3
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from fastapi.testclient import TestClient  # noqa: E402

from memotrace.server.app import create_app  # noqa: E402
from tests.test_contacts import make_contact_db  # noqa: E402
from tests.test_db import USER, make_shard  # noqa: E402


def make_session_db(path):
    conn = sqlite3.connect(path)
    conn.execute('CREATE TABLE SessionTable (username TEXT, unread_count INTEGER, summary TEXT, '
                 'last_timestamp INTEGER, sort_timestamp INTEGER)')
    conn.executemany('INSERT INTO SessionTable VALUES (?,?,?,?,?)', [
        ('wxid_a', 2, 'hello', 200, 200),
        (USER, 0, 'latest', 300, 300),
        ('9@chatroom', 1, 'group', 100, 100),
    ])
    conn.commit()
    conn.close()


class ServerTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        root = Path(tmp.name)
        for sub in ('message', 'contact', 'session'):
            (root / sub).mkdir()
        make_shard(root / 'message' / 'message_0.db', [1, 3, 5, 7])
        make_shard(root / 'message' / 'message_1.db', [2, 4, 6, 8])
        make_contact_db(root / 'contact' / 'contact.db')
        make_session_db(root / 'session' / 'session.db')
        self.client = TestClient(create_app(root, 'wxid_me'))
        self.client.__enter__()
        self.addCleanup(self.client.__exit__, None, None, None)

    def test_conversations_sorted_with_names(self):
        data = self.client.get('/api/conversations').json()
        self.assertEqual([c['username'] for c in data], [USER, 'wxid_a', '9@chatroom'])
        self.assertEqual(data[1]['name'], '小艾')
        self.assertEqual(data[0]['name'], USER)
        self.assertEqual((data[1]['unread'], data[1]['summary']), (2, 'hello'))
        self.assertEqual([c['is_group'] for c in data], [False, False, True])

    def test_messages_paginate_with_cursor(self):
        url = '/api/conversations/' + USER + '/messages'
        p1 = self.client.get(url, params={'limit': 4}).json()
        self.assertEqual([m['sort_seq'] for m in p1['messages']], [5, 6, 7, 8])
        self.assertEqual(p1['next_cursor'], 5)
        p2 = self.client.get(url, params={'limit': 4, 'before': p1['next_cursor']}).json()
        self.assertEqual([m['sort_seq'] for m in p2['messages']], [1, 2, 3, 4])
        self.assertEqual(p2['messages'][0]['kind'], 'text')
        self.assertEqual(p2['messages'][0]['text'], 'm1')

    def test_media_endpoint(self):
        from tests.test_media import PNG, make_v4_dat
        md5_png = 'a' * 32
        md5_dat = 'b' * 32
        with tempfile.TemporaryDirectory() as tmp:
            media_dir = Path(tmp) / 'media'
            media_dir.mkdir()
            (media_dir / (md5_png + '.png')).write_bytes(PNG)
            (media_dir / (md5_dat + '.dat')).write_bytes(make_v4_dat(PNG + b'tail', 0x21))
            (Path(tmp) / 'secret.png').write_bytes(PNG)
            root = Path(tmp) / 'db'
            for sub in ('message', 'contact', 'session'):
                (root / sub).mkdir(parents=True)
            make_shard(root / 'message' / 'message_0.db', [1])
            import hashlib
            table = 'Msg_' + hashlib.md5(USER.encode()).hexdigest()
            conn = sqlite3.connect(root / 'message' / 'message_0.db')
            for seq, md5 in ((10, md5_png), (11, md5_dat), (12, '../secret'), (13, 'c' * 32)):
                xml = '<msg><img md5="%s"/></msg>' % md5
                conn.execute(
                    'INSERT INTO ' + table + ' (server_id, local_type, sort_seq, real_sender_id, create_time, status, '
                    'upload_status, server_seq, origin_source, message_content) VALUES (?, 3, ?, 1, ?, 0, 0, 0, 0, ?)',
                    (7000 + seq, seq, seq * 10, xml))
            conn.commit()
            conn.close()
            with TestClient(create_app(root, 'wxid_me', media_dir=media_dir, xor_key=0x21)) as client:
                ok = client.get('/api/media/%s/7010' % USER)
                self.assertEqual(ok.status_code, 200)
                self.assertEqual(ok.headers['content-type'], 'image/png')
                self.assertEqual(ok.headers['x-content-type-options'], 'nosniff')
                self.assertEqual(ok.content, PNG)
                dat = client.get('/api/media/%s/7011' % USER)
                self.assertEqual((dat.status_code, dat.content), (200, PNG + b'tail'))
                self.assertEqual(client.get('/api/media/%s/7012' % USER).status_code, 404)  # 非法 md5 被丢弃
                self.assertEqual(client.get('/api/media/%s/7013' % USER).status_code, 404)  # 文件不存在
                self.assertEqual(client.get('/api/media/%s/7001' % USER).status_code, 404)  # 不是图片消息
                self.assertEqual(client.get('/api/media/%s/999999' % USER).status_code, 404)
                self.assertEqual(client.get('/api/media/%s/abc' % USER).status_code, 422)
            with TestClient(create_app(root, 'wxid_me')) as client:
                self.assertEqual(client.get('/api/media/%s/7010' % USER).status_code, 404)

    def test_file_download_endpoint(self):
        import hashlib
        md5 = 'e' * 32
        with tempfile.TemporaryDirectory() as tmp:
            files = Path(tmp) / 'media' / 'files'
            files.mkdir(parents=True)
            (files / (md5 + '.pdf')).write_bytes(b'%PDF-1.4 demo')
            root = Path(tmp) / 'db'
            for sub in ('message', 'contact', 'session'):
                (root / sub).mkdir(parents=True)
            make_shard(root / 'message' / 'message_0.db', [1])
            table = 'Msg_' + hashlib.md5(USER.encode()).hexdigest()
            conn = sqlite3.connect(root / 'message' / 'message_0.db')
            cases = [(10, 'a"b/../c.pdf', md5, 'pdf'), (11, 'x.pdf', 'f' * 32, 'pdf'), (12, 'x.pdf', md5, '../')]
            for seq, name, m5, ext in cases:
                xml = ('<msg><appmsg><title>%s</title><appattach><totallen>9</totallen><fileext>%s</fileext>'
                       '<md5>%s</md5></appattach></appmsg></msg>' % (name.replace('"', '&quot;'), ext, m5))
                conn.execute(
                    'INSERT INTO ' + table + ' (server_id, local_type, sort_seq, real_sender_id, create_time, status, '
                    'upload_status, server_seq, origin_source, message_content) VALUES (?, 25769803825, ?, 1, ?, 0, 0, 0, 0, ?)',
                    (8000 + seq, seq, seq * 10, xml))
            conn.commit()
            conn.close()
            with TestClient(create_app(root, 'wxid_me', media_dir=Path(tmp) / 'media')) as client:
                ok = client.get('/api/file/%s/8010' % USER)
                self.assertEqual((ok.status_code, ok.content), (200, b'%PDF-1.4 demo'))
                self.assertEqual(ok.headers['content-type'], 'application/octet-stream')
                disp = ok.headers['content-disposition']
                self.assertTrue(disp.startswith('attachment;'))
                self.assertNotIn('"', disp)
                self.assertNotIn('/', disp.split("''", 1)[1])
                self.assertEqual(client.get('/api/file/%s/8011' % USER).status_code, 404)  # 文件不存在
                self.assertEqual(client.get('/api/file/%s/8012' % USER).status_code, 404)  # 非法扩展名被丢弃
                self.assertEqual(client.get('/api/file/%s/7001' % USER).status_code, 404)  # 不是文件消息
                self.assertEqual(client.get('/api/file/%s/abc' % USER).status_code, 422)
            with TestClient(create_app(root, 'wxid_me')) as client:
                self.assertEqual(client.get('/api/file/%s/8010' % USER).status_code, 404)

    def test_voice_endpoint(self):
        import hashlib
        from tests.test_voice import SILK, sine_pcm
        from memotrace.core import voice as voice_mod
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / 'db'
            for sub in ('message', 'contact', 'session'):
                (root / sub).mkdir(parents=True)
            make_shard(root / 'message' / 'message_0.db', [1])
            table = 'Msg_' + hashlib.md5(USER.encode()).hexdigest()
            conn = sqlite3.connect(root / 'message' / 'message_0.db')
            for seq, typ in ((10, 34), (11, 34), (12, 34)):
                conn.execute(
                    'INSERT INTO ' + table + ' (server_id, local_type, sort_seq, real_sender_id, create_time, status, '
                    'upload_status, server_seq, origin_source, message_content) VALUES (?, ?, ?, 1, ?, 0, 0, 0, 0, ?)',
                    (6000 + seq, typ, seq, seq * 10, '<msg><voicemsg voicelength="500"/></msg>'))
            conn.commit()
            conn.close()
            media = sqlite3.connect(root / 'message' / 'media_0.db')
            media.execute('CREATE TABLE VoiceInfo (svr_id INTEGER, voice_data BLOB)')
            media.execute('INSERT INTO VoiceInfo VALUES (?, ?)', (6010, b'\x02' + SILK))
            media.execute('INSERT INTO VoiceInfo VALUES (?, ?)', (6012, b'not silk'))
            media.commit()
            media.close()
            cache = Path(tmp) / 'cache'
            ok_app = create_app(root, 'wxid_me', voice_decoder=lambda s, r: sine_pcm(), voice_cache=cache)
            with TestClient(ok_app) as client:
                if voice_mod.find_ffmpeg() is not None:
                    ok = client.get('/api/voice/%s/6010' % USER)
                    self.assertEqual(ok.status_code, 200)
                    self.assertEqual(ok.headers['content-type'], 'audio/mpeg')
                    self.assertEqual(ok.headers['x-content-type-options'], 'nosniff')
                    self.assertGreater(len(ok.content), 1000)
                self.assertEqual(client.get('/api/voice/%s/6011' % USER).status_code, 404)  # 没有语音数据
                self.assertEqual(client.get('/api/voice/%s/6012' % USER).status_code, 422)  # 不是 silk
                self.assertEqual(client.get('/api/voice/%s/7001' % USER).status_code, 404)  # 不是语音消息
                self.assertEqual(client.get('/api/voice/%s/abc' % USER).status_code, 422)
            def boom(silk, rate):
                raise voice_mod.MissingDependency('缺少语音解码依赖')
            with TestClient(create_app(root, 'wxid_me', voice_decoder=boom, voice_cache=Path(tmp) / 'c2')) as client:
                if voice_mod.find_ffmpeg() is not None:
                    self.assertEqual(client.get('/api/voice/%s/6010' % USER).status_code, 503)

    def test_video_endpoint_with_ranges(self):
        import hashlib
        md5 = 'a' * 32
        data = bytes(range(256)) * 40
        with tempfile.TemporaryDirectory() as tmp:
            media = Path(tmp) / 'media'
            (media / 'msg' / 'video' / '2024-05').mkdir(parents=True)
            (media / 'msg' / 'video' / '2024-05' / 'v.mp4').write_bytes(data)
            root = Path(tmp) / 'db'
            for sub in ('message', 'contact', 'session', 'hardlink'):
                (root / sub).mkdir(parents=True)
            make_shard(root / 'message' / 'message_0.db', [1])
            table = 'Msg_' + hashlib.md5(USER.encode()).hexdigest()
            conn = sqlite3.connect(root / 'message' / 'message_0.db')
            for seq, typ, m5 in ((10, 43, md5), (11, 43, 'b' * 32), (12, 1, md5)):
                xml = "<msg><videomsg md5='%s' playlength='3'/></msg>" % m5
                conn.execute(
                    'INSERT INTO ' + table + ' (server_id, local_type, sort_seq, real_sender_id, create_time, status, '
                    'upload_status, server_seq, origin_source, message_content) VALUES (?, ?, ?, 1, ?, 0, 0, 0, 0, ?)',
                    (5000 + seq, typ, seq, seq * 10, xml))
            conn.commit()
            conn.close()
            hl = sqlite3.connect(root / 'hardlink' / 'hardlink.db')
            hl.execute('CREATE TABLE dir2id (username TEXT)')
            hl.execute("INSERT INTO dir2id(username) VALUES ('2024-05')")
            hl.execute('CREATE TABLE video_hardlink_info_v3 (md5 TEXT, type INTEGER, file_name TEXT, dir1 INTEGER, '
                       'dir2 INTEGER, extra_buffer BLOB)')
            hl.execute("INSERT INTO video_hardlink_info_v3 VALUES (?, 4, 'v.mp4', 1, 0, NULL)", (md5,))
            hl.commit()
            hl.close()
            with TestClient(create_app(root, 'wxid_me', media_dir=media)) as client:
                whole = client.get('/api/video/%s/5010' % USER)
                self.assertEqual((whole.status_code, whole.content), (200, data))
                self.assertEqual(whole.headers['content-type'], 'video/mp4')
                self.assertEqual(whole.headers['accept-ranges'], 'bytes')
                self.assertEqual(whole.headers['x-content-type-options'], 'nosniff')
                part = client.get('/api/video/%s/5010' % USER, headers={'Range': 'bytes=10-19'})
                self.assertEqual((part.status_code, part.content), (206, data[10:20]))
                self.assertEqual(part.headers['content-range'], 'bytes 10-19/%d' % len(data))
                tail = client.get('/api/video/%s/5010' % USER, headers={'Range': 'bytes=-5'})
                self.assertEqual((tail.status_code, tail.content), (206, data[-5:]))
                bad = client.get('/api/video/%s/5010' % USER, headers={'Range': 'bytes=999999-'})
                self.assertEqual(bad.status_code, 416)
                self.assertEqual(bad.headers['content-range'], 'bytes */%d' % len(data))
                self.assertEqual(client.get('/api/video/%s/5011' % USER).status_code, 404)  # 无 hardlink 记录
                self.assertEqual(client.get('/api/video/%s/5012' % USER).status_code, 404)  # 不是视频消息
                self.assertEqual(client.get('/api/video/%s/abc' % USER).status_code, 422)
            with TestClient(create_app(root, 'wxid_me')) as client:
                self.assertEqual(client.get('/api/video/%s/5010' % USER).status_code, 404)

    def test_exports_download_full_or_date_filtered_history(self):
        import csv
        import io

        url = f'/api/conversations/{USER}/export/'
        csv_res = self.client.get(url + 'csv')
        self.assertEqual(csv_res.status_code, 200)
        self.assertTrue(csv_res.headers['content-type'].startswith('text/csv'))
        self.assertEqual(csv_res.headers['content-disposition'], 'attachment; filename="memotrace-chat.csv"')
        self.assertEqual(csv_res.headers['cache-control'], 'no-store')
        self.assertEqual(csv_res.headers['x-content-type-options'], 'nosniff')
        rows = list(csv.DictReader(io.StringIO(csv_res.content.decode('utf-8-sig'))))
        self.assertEqual([row['内容'] for row in rows], [f'm{i}' for i in range(1, 9)])

        html_res = self.client.get(url + 'html', params={'start': 20, 'end': 40})
        self.assertEqual(html_res.status_code, 200)
        self.assertEqual(html_res.text.count('<article>'), 3)
        for i in (2, 3, 4):
            self.assertIn(f'<p dir="auto">m{i}</p>', html_res.text)
        empty = self.client.get(url + 'html', params={'start': 100})
        self.assertIn('所选范围没有消息', empty.text)
        self.assertEqual(self.client.get(url + 'json').json(), [])

    def test_export_rejects_invalid_parameters_and_group_training(self):
        url = f'/api/conversations/{USER}/export/'
        self.assertEqual(self.client.get(url + 'zip').status_code, 422)
        self.assertEqual(self.client.get(url + 'csv', params={'start': 40, 'end': 20}).status_code, 422)
        self.assertEqual(self.client.get(url + 'csv', params={'start': 2**63}).status_code, 422)
        self.assertEqual(self.client.get('/api/conversations/9@chatroom/export/json').status_code, 422)

    def test_index_page_is_served_and_self_contained(self):
        res = self.client.get('/')
        self.assertEqual(res.status_code, 200)
        self.assertIn('text/html', res.headers['content-type'])
        html = res.text
        self.assertIn('Content-Security-Policy', html)
        self.assertNotIn('http://', html)
        self.assertNotIn('https://', html)
        self.assertNotIn('innerHTML', html)
        self.assertNotIn('<script src', html)

    def test_search_and_seek_endpoints(self):
        hits = self.client.get('/api/conversations/' + USER + '/search', params={'q': 'm5'}).json()['hits']
        self.assertEqual([h['sort_seq'] for h in hits], [5])
        self.assertEqual(self.client.get('/api/conversations/' + USER + '/search', params={'q': ''}).json(), {'hits': []})
        evil = self.client.get('/api/conversations/' + USER + '/search', params={'q': '"x" OR y'})
        self.assertEqual(evil.status_code, 200)
        self.assertEqual(self.client.get('/api/conversations/' + USER + '/seek', params={'ts': 35}).json(), {'sort_seq': 4})
        self.assertEqual(self.client.get('/api/conversations/nobody/seek', params={'ts': 1}).json(), {'sort_seq': None})
        self.assertEqual(self.client.get('/api/conversations/' + USER + '/seek', params={'ts': 'x'}).status_code, 422)
        self.assertEqual(self.client.get('/api/conversations/' + USER + '/search', params={'q': 'a' * 201}).status_code, 422)

    def test_after_cursor_and_exclusive_with_before(self):
        url = '/api/conversations/' + USER + '/messages'
        res = self.client.get(url, params={'after': 4, 'limit': 3}).json()
        self.assertEqual([m['sort_seq'] for m in res['messages']], [5, 6, 7])
        self.assertEqual(res['next_cursor'], 7)
        tail = self.client.get(url, params={'after': 7, 'limit': 3}).json()
        self.assertEqual(([m['sort_seq'] for m in tail['messages']], tail['next_cursor']), ([8], None))
        self.assertEqual(self.client.get(url, params={'after': 1, 'before': 5}).status_code, 422)

    def test_limit_is_validated(self):
        url = '/api/conversations/' + USER + '/messages'
        self.assertEqual(self.client.get(url, params={'limit': 0}).status_code, 422)
        self.assertEqual(self.client.get(url, params={'limit': 1000}).status_code, 422)
        self.assertEqual(self.client.get(url, params={'before': 'abc'}).status_code, 422)

    def test_unknown_conversation_is_empty_and_hostile_name_is_harmless(self):
        for name in ('nobody', "x'; DROP TABLE Name2Id;--"):
            res = self.client.get('/api/conversations/' + name + '/messages')
            self.assertEqual(res.status_code, 200)
            self.assertEqual(res.json(), {'messages': [], 'next_cursor': None})


if __name__ == '__main__':
    unittest.main()
