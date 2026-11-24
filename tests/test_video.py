import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from memotrace.core import video as v  # noqa: E402


class ParseRangeTest(unittest.TestCase):
    def test_no_header_or_unsupported_means_whole(self):
        for h in (None, '', 'items=0-1', 'bytes=0-1,5-9', 'bytes=-', 'garbage'):
            self.assertIsNone(v.parse_range(h, 100), h)

    def test_valid_ranges(self):
        self.assertEqual(v.parse_range('bytes=0-9', 100), (0, 9))
        self.assertEqual(v.parse_range('bytes=90-', 100), (90, 99))
        self.assertEqual(v.parse_range('bytes=90-500', 100), (90, 99))  # 终点超出则截断
        self.assertEqual(v.parse_range('bytes=-10', 100), (90, 99))
        self.assertEqual(v.parse_range('bytes=-500', 100), (0, 99))

    def test_unsatisfiable(self):
        for h, size in (('bytes=100-', 100), ('bytes=50-10', 100), ('bytes=-0', 100), ('bytes=0-5', 0)):
            with self.assertRaises(v.RangeNotSatisfiable):
                v.parse_range(h, size)


class IterFileTest(unittest.TestCase):
    def test_reads_exact_slice_in_chunks(self):
        data = bytes(range(256)) * 2000  # 512000 字节，超过一个 CHUNK
        with tempfile.TemporaryDirectory() as d:
            p = Path(d) / 'a.bin'
            p.write_bytes(data)
            got = b''.join(v.iter_file(p, 1000, 400000))
            self.assertEqual(got, data[1000:400001])
            self.assertGreater(len(list(v.iter_file(p, 0, len(data) - 1))), 1)


if __name__ == '__main__':
    unittest.main()
