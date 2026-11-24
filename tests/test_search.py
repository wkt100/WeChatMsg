import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from memotrace.core.parsers import ParsedMessage  # noqa: E402
from memotrace.core.search import SearchIndex  # noqa: E402


def pm(seq, text, kind='text', t=None):
    return ParsedMessage(local_id=seq, server_id=seq, sort_seq=seq, create_time=t or seq * 10, talker='u',
                         sender='s', sender_name='s', is_sender=False, kind=kind, text=text)


class SearchTest(unittest.TestCase):
    def setUp(self):
        self.idx = SearchIndex()
        self.addCleanup(self.idx.close)
        n = self.idx.add('u', [pm(1, '周末聚餐的地方定了吗'), pm(2, '定在外滩附近'), pm(3, '[图片]', 'image'),
                               pm(4, '100% 完成_ok'), pm(5, 'say "hi" OR bye'), pm(6, '聚餐的地方')])
        self.assertEqual(n, 5)  # 图片不入索引
        self.idx.add('other', [pm(7, '聚餐的地方在别处')])

    def seqs(self, q, **kw):
        return [h.sort_seq for h in self.idx.search('u', q, **kw)]

    def test_trigram_hits_newest_first_and_scoped_to_talker(self):
        self.assertEqual(self.seqs('聚餐的'), [6, 1])

    def test_short_query_falls_back_to_like(self):
        self.assertEqual(self.seqs('外滩'), [2])
        self.assertEqual(self.seqs('定'), [2, 1])

    def test_like_wildcards_are_literal(self):
        self.assertEqual(self.seqs('%'), [4])
        self.assertEqual(self.seqs('_'), [4])

    def test_fts_syntax_is_neutralised(self):
        self.assertEqual(self.seqs('"hi" OR bye'), [5])
        self.assertEqual(self.seqs('hi" NOT "x'), [])
        self.assertEqual(self.seqs('   '), [])

    def test_image_not_indexed_and_limit(self):
        self.assertEqual(self.seqs('[图片]'), [])
        self.assertEqual(len(self.idx.search('u', '地方', limit=1)), 1)

    def test_clear_and_has(self):
        self.assertTrue(self.idx.has('u'))
        self.idx.clear('u')
        self.assertFalse(self.idx.has('u'))
        self.assertTrue(self.idx.has('other'))


if __name__ == '__main__':
    unittest.main()
