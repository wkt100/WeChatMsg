import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from memotrace.core import models  # noqa: E402


def make_row(**over):
    row = {
        'local_id': 1, 'server_id': 1001, 'sort_seq': 10, 'local_type': 1,
        'sender_username': 'wxid_friend', 'create_time': 100, 'status': 2,
        'message_content': 'hello', 'compress_content': None, 'packed_info_data': None,
    }
    row.update(over)
    return row


class DecodeBlobTest(unittest.TestCase):
    def test_none_and_str(self):
        self.assertEqual(models.decode_blob(None), '')
        self.assertEqual(models.decode_blob('abc'), 'abc')

    def test_plain_bytes_and_invalid_utf8(self):
        self.assertEqual(models.decode_blob('你好'.encode('utf-8')), '你好')
        self.assertEqual(models.decode_blob(b'a\xffb'), 'a�b')

    @unittest.skipIf(models.zstandard is None, 'zstandard 未安装')
    def test_zstd_roundtrip(self):
        data = models.zstandard.ZstdCompressor().compress('压缩内容'.encode('utf-8'))
        self.assertTrue(data.startswith(models.ZSTD_MAGIC))
        self.assertEqual(models.decode_blob(data), '压缩内容')


class RawMessageTest(unittest.TestCase):
    def test_from_row_friend_message(self):
        msg = models.RawMessage.from_row(make_row(), 'wxid_friend', 'wxid_me')
        self.assertFalse(msg.is_sender)
        self.assertEqual((msg.sender, msg.content, msg.sort_seq), ('wxid_friend', 'hello', 10))

    def test_from_row_my_message(self):
        msg = models.RawMessage.from_row(make_row(sender_username='wxid_me'), 'wxid_friend', 'wxid_me')
        self.assertTrue(msg.is_sender)

    def test_xml_prefers_compress_content(self):
        row = make_row(local_type=models.MsgType.LINK, message_content='fallback',
                       compress_content=b'<msg>x</msg>')
        msg = models.RawMessage.from_row(row, 'wxid_friend', 'wxid_me')
        self.assertEqual(msg.xml, '<msg>x</msg>')
        self.assertEqual(models.RawMessage.from_row(make_row(), 't', 'm').xml, 'hello')

    def test_frozen(self):
        msg = models.RawMessage.from_row(make_row(), 'wxid_friend', 'wxid_me')
        with self.assertRaises(Exception):
            msg.content = 'changed'


if __name__ == '__main__':
    unittest.main()
