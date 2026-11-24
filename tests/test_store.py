import sqlite3
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from memotrace.core import db  # noqa: E402
from memotrace.core.store import ChatStore  # noqa: E402
from tests.test_contacts import make_contact_db  # noqa: E402
from tests.test_db import USER, TABLE, make_shard  # noqa: E402

QUOTE_XML = ('<msg><appmsg><title>回复</title><type>57</type><refermsg><svrid>%d</svrid>'
             '<displayname>x</displayname><content>y</content></refermsg></appmsg></msg>')


def add_quote(path, sort_seq, target_server_id):
    conn = sqlite3.connect(path)
    conn.execute(
        'INSERT INTO ' + TABLE + ' (server_id, local_type, sort_seq, real_sender_id, create_time, status, '
        'upload_status, server_seq, origin_source, message_content) VALUES (?, ?, ?, 1, ?, 0, 0, 0, 0, ?)',
        (5000 + sort_seq, 244813135921, sort_seq, sort_seq * 10, QUOTE_XML % target_server_id))
    conn.commit()
    conn.close()


class ChatStoreTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        root = Path(tmp.name)
        (root / 'message').mkdir()
        (root / 'contact').mkdir()
        make_shard(root / 'message' / 'message_0.db', [1, 3, 5, 7])
        make_shard(root / 'message' / 'message_1.db', [2, 4, 6, 8])
        add_quote(root / 'message' / 'message_1.db', 9, 1003)  # 引用另一个分片里的 sort_seq=3
        add_quote(root / 'message' / 'message_0.db', 10, 424242)  # 原文不存在
        make_contact_db(root / 'contact' / 'contact.db')
        self.store = ChatStore(root, 'wxid_me')
        self.addCleanup(self.store.close)

    def seqs(self, msgs):
        return [m.sort_seq for m in msgs]

    def test_history_pages_walk_back_without_gaps(self):
        p1 = self.store.history(USER, None, 4)
        self.assertEqual(self.seqs(p1.messages), [7, 8, 9, 10])
        self.assertEqual(p1.next_cursor, 7)
        p2 = self.store.history(USER, p1.next_cursor, 4)
        self.assertEqual(self.seqs(p2.messages), [3, 4, 5, 6])
        p3 = self.store.history(USER, p2.next_cursor, 4)
        self.assertEqual(self.seqs(p3.messages), [1, 2])
        self.assertIsNone(p3.next_cursor)

    def test_exact_last_page_still_offers_cursor(self):
        page = self.store.history(USER, 5, 4)  # 恰好 4 条：1..4
        self.assertEqual(self.seqs(page.messages), [1, 2, 3, 4])
        self.assertEqual(page.next_cursor, 1)
        self.assertEqual(self.store.history(USER, 1, 4).messages, [])

    def test_quote_resolves_across_shards(self):
        quote = self.store.history(USER, None, 2).messages[0]
        self.assertEqual(quote.kind, 'quote')
        self.assertEqual(quote.data['origin']['sort_seq'], 3)
        self.assertEqual(quote.data['origin']['text'], 'm3')

    def test_quote_with_missing_origin_is_kept(self):
        quote = self.store.history(USER, None, 1).messages[0]
        self.assertEqual(quote.kind, 'quote')
        self.assertNotIn('origin', quote.data)

    def test_iter_parsed_streams_in_order_with_range(self):
        msgs = list(self.store.iter_parsed(USER, start=30, end=60))
        self.assertEqual(self.seqs(msgs), [3, 4, 5, 6])

    def test_history_after_walks_forward_across_shards(self):
        p1 = self.store.history_after(USER, 0, 4)
        self.assertEqual(self.seqs(p1.messages), [1, 2, 3, 4])
        self.assertEqual(p1.next_cursor, 4)
        p2 = self.store.history_after(USER, p1.next_cursor, 4)
        self.assertEqual(self.seqs(p2.messages), [5, 6, 7, 8])
        p3 = self.store.history_after(USER, p2.next_cursor, 4)
        self.assertEqual(self.seqs(p3.messages), [9, 10])
        self.assertIsNone(p3.next_cursor)
        self.assertEqual(self.store.history_after(USER, 10, 4).messages, [])

    def test_unknown_conversation_is_empty(self):
        page = self.store.history('nobody')
        self.assertEqual((page.messages, page.next_cursor), ([], None))


class ChatStoreWithoutContactsTest(unittest.TestCase):
    def test_missing_contact_db_falls_back_to_wxid(self):
        with tempfile.TemporaryDirectory() as d:
            root = Path(d)
            (root / 'message').mkdir()
            make_shard(root / 'message' / 'message_0.db', [1])
            with ChatStore(root, 'wxid_me') as store:
                msg = store.history(USER).messages[0]
                self.assertEqual(msg.sender_name, USER)


if __name__ == '__main__':
    unittest.main()
