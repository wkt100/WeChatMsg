import sqlite3
import tempfile
import unittest
from contextlib import closing
from pathlib import Path
from unittest.mock import patch

from fastapi.testclient import TestClient

from memotrace.core.v3_content import _extra_message_class
from memotrace.server.app import create_app
from tests.test_v3 import TALKER, make_shard


class V3MediaTest(unittest.TestCase):
    def test_local_media_and_precise_ids(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            database = root / 'archive'
            database.mkdir()
            account = root / 'account'
            image = account / 'FileStorage/MsgAttach/example/Image/local.dat'
            image.parent.mkdir(parents=True)
            png = b'\x89PNG\r\n\x1a\nthumbnail'
            image.write_bytes(bytes(byte ^ 0x52 for byte in png))
            server_id = 6774109186721761029
            md5 = 'a' * 32
            shard = database / 'MSG0.db'
            make_shard(shard, [
                (1, server_id, 3, 0, 1, 10, 10000, TALKER, ''),
                (2, server_id + 1, 34, 0, 0, 20, 20000, TALKER, '<msg><voicemsg voicelength="1000"/></msg>'),
                (3, server_id + 2, 47, 0, 0, 30, 30000, TALKER, f'<msg><emoji md5="{md5}"/></msg>'),
                (4, server_id + 3, 3, 0, 0, 40, 40000, TALKER, ''),
            ])
            extra = _extra_message_class()()
            extra.items.add(kind=3, value=r'wxid_demo\FileStorage\MsgAttach\example\Image\local.dat')
            invalid = _extra_message_class()()
            invalid.items.add(kind=4, value=r'wxid_demo\FileStorage\MsgAttach\..\..\outside.png')
            (account / 'outside.png').write_bytes(png)
            with closing(sqlite3.connect(shard)) as conn, conn:
                conn.execute('ALTER TABLE MSG ADD COLUMN BytesExtra BLOB')
                conn.executemany('UPDATE MSG SET BytesExtra = ? WHERE localId = ?', [
                    (extra.SerializeToString(), 1), (invalid.SerializeToString(), 4),
                ])
            multi = database / 'Multi'
            multi.mkdir()
            with closing(sqlite3.connect(multi / 'MediaMSG0.db')) as conn, conn:
                conn.execute('CREATE TABLE Media (Reserved0 INTEGER, Buf BLOB)')
                conn.execute('INSERT INTO Media VALUES (?, ?)', (server_id + 1, b'#!SILK_V3voice'))
            with closing(sqlite3.connect(database / 'Emotion.db')) as conn, conn:
                conn.execute('CREATE TABLE EmotionItem (MD5 TEXT, Data BLOB, Thumb BLOB)')
                conn.execute('INSERT INTO EmotionItem VALUES (?, ?, ?)', (md5.upper(), b'invalid', png))
            with closing(sqlite3.connect(database / 'MicroMsg.db')) as conn, conn:
                conn.execute('CREATE TABLE Contact (UserName TEXT, Alias TEXT, Type INTEGER, Remark TEXT, NickName TEXT, '
                             'SmallHeadImgUrl TEXT, BigHeadImgUrl TEXT)')
                conn.execute('CREATE TABLE Session (strUsrName TEXT, nOrder INTEGER, nUnReadCount INTEGER, strContent TEXT, nTime INTEGER)')
                conn.executemany('INSERT INTO Session VALUES (?, 1, 0, "", 1)', [(TALKER,), ('gh_public',), ('brandsessionholder',)])
            with TestClient(create_app(database, 'wxid_demo', version=3, media_dir=account)) as client:
                self.assertEqual([session['username'] for session in client.get('/api/conversations').json()], [TALKER])
                messages = client.get(f'/api/conversations/{TALKER}/messages').json()['messages']
                self.assertEqual([message['server_id'] for message in messages], [str(server_id + index) for index in range(4)])
                self.assertEqual(client.get(f'/api/media/{TALKER}/{server_id}').content, png)
                self.assertEqual(client.get(f'/api/media/{TALKER}/{server_id + 3}').status_code, 404)
                self.assertEqual(client.get(f'/api/sticker/{TALKER}/{server_id + 2}').content, png)
                with patch('memotrace.server.app.VoiceConverter.to_mp3', return_value=b'mp3') as convert:
                    voice = client.get(f'/api/voice/{TALKER}/{server_id + 1}')
                    self.assertEqual(voice.status_code, 200)
                    self.assertEqual(voice.content, b'mp3')
                    convert.assert_called_once_with(b'#!SILK_V3voice')
                self.assertIn('微笑', client.get('/api/builtin-emojis').json())
                self.assertEqual(client.get('/api/builtin-emojis/微笑').status_code, 200)
