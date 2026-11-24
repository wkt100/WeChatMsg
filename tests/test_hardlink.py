import sqlite3
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from memotrace.core import hardlink as h  # noqa: E402


def pb_string(field, text):
    data = text.encode('utf-8')
    return bytes([(field << 3) | 2, len(data)]) + data


class ParseDir3Test(unittest.TestCase):
    def test_reads_field_one(self):
        self.assertEqual(h.parse_dir3(pb_string(1, '2024-05')), '2024-05')

    def test_skips_other_fields_first(self):
        data = bytes([0x10, 0x96, 0x01]) + pb_string(3, 'x') + pb_string(1, 'abc')
        self.assertEqual(h.parse_dir3(data), 'abc')

    def test_malformed_returns_empty(self):
        for bad in (None, b'', b'\x0a\x7f' + b'ab', b'\x0a\x02\xff\xfe', b'\x80', b'\x0f'):
            self.assertEqual(h.parse_dir3(bad), '')


class SafeSegmentTest(unittest.TestCase):
    def test_cases(self):
        for ok in ('2024-05', 'a.mp4', 'wxid_x'):
            self.assertTrue(h.safe_segment(ok), ok)
        for bad in ('', None, '.', '..', 'a/b', 'a\\b', 'C:x', 'a\x00b', '../x'):
            self.assertFalse(h.safe_segment(bad), repr(bad))


class VideoPathTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        path = Path(tmp.name) / 'hardlink.db'
        c = sqlite3.connect(path)
        c.execute('CREATE TABLE dir2id (username TEXT)')
        c.executemany('INSERT INTO dir2id(username) VALUES (?)', [('2024-05',), ('abcd',), ('..',)])
        c.execute('CREATE TABLE video_hardlink_info_v3 (md5 TEXT, type INTEGER, file_name TEXT, dir1 INTEGER, '
                  'dir2 INTEGER, extra_buffer BLOB)')
        rows = [
            ('a' * 32, 5, 'v.mp4', 1, 2, pb_string(1, 'dir3x')),
            ('b' * 32, 4, 'old.mp4', 1, 0, None),
            ('c' * 32, 5, 'v.mp4', 1, 2, b'\x0a\x7f'),
            ('d' * 32, 4, '../evil.mp4', 1, 0, None),
            ('e' * 32, 4, 'x.mp4', 3, 0, None),
        ]
        c.executemany('INSERT INTO video_hardlink_info_v3 VALUES (?,?,?,?,?,?)', rows)
        c.commit()
        c.close()
        self.store = h.HardlinkStore(path)
        self.addCleanup(self.store.close)

    def test_type5_layout(self):
        self.assertEqual(self.store.video_path('a' * 32), Path('msg/video/2024-05/abcd/Rec/dir3x/V/v.mp4'))

    def test_other_type_layout(self):
        self.assertEqual(self.store.video_path('b' * 32), Path('msg/video/2024-05/old.mp4'))

    def test_unsafe_or_missing_is_none(self):
        self.assertIsNone(self.store.video_path('c' * 32))  # dir3 解析失败
        self.assertIsNone(self.store.video_path('d' * 32))  # 文件名含 ..
        self.assertIsNone(self.store.video_path('e' * 32))  # 目录名为 ..
        self.assertIsNone(self.store.video_path('f' * 32))  # 无记录

    def test_missing_db_is_none(self):
        self.assertIsNone(h.HardlinkStore(Path('nope') / 'hardlink.db').video_path('a' * 32))


if __name__ == '__main__':
    unittest.main()
