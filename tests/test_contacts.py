import sqlite3
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from memotrace.core import contacts  # noqa: E402


def make_contact_db(path):
    conn = sqlite3.connect(path)
    conn.execute('CREATE TABLE contact (username TEXT, alias TEXT, local_type INTEGER, remark TEXT, '
                 'nick_name TEXT, small_head_url TEXT, big_head_url TEXT)')
    rows = [
        ('wxid_a', 'alice01', 1, '小艾', 'Alice', 'http://s/a', 'http://b/a'),
        ('wxid_b', '', 1, '', 'Bob', None, 'http://b/b'),
        ('wxid_c', 'carol', 1, None, None, None, None),
        ('wxid_d', None, 2, None, None, None, None),
        ('', 'ignored', 1, 'x', 'x', 'x', 'x'),
    ]
    conn.executemany('INSERT INTO contact VALUES (?,?,?,?,?,?,?)', rows)
    conn.commit()
    conn.close()


class ContactBookTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        path = Path(tmp.name) / 'contact.db'
        make_contact_db(path)
        self.book = contacts.load_contacts(path)

    def test_skips_empty_username(self):
        self.assertEqual(len(self.book), 4)
        self.assertNotIn('', self.book)

    def test_display_name_priority(self):
        self.assertEqual(self.book.display_name('wxid_a'), '小艾')  # 备注优先
        self.assertEqual(self.book.display_name('wxid_b'), 'Bob')  # 其次昵称
        self.assertEqual(self.book.display_name('wxid_c'), 'carol')  # 再次微信号
        self.assertEqual(self.book.display_name('wxid_d'), 'wxid_d')  # 最后 wxid

    def test_avatar_prefers_small_then_big(self):
        self.assertEqual(self.book.get('wxid_a').avatar_url, 'http://s/a')
        self.assertEqual(self.book.get('wxid_b').avatar_url, 'http://b/b')
        self.assertEqual(self.book.get('wxid_c').avatar_url, '')

    def test_unknown_contact_placeholder(self):
        c = self.book.get('wxid_gone')
        self.assertEqual((c.username, c.display_name), ('wxid_gone', 'wxid_gone'))
        self.assertNotIn('wxid_gone', self.book)


if __name__ == '__main__':
    unittest.main()
