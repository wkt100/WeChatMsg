import struct
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from memotrace.core import media  # noqa: E402

try:
    from Crypto.Cipher import AES

    def ecb_encrypt(key, data):
        return AES.new(key, AES.MODE_ECB).encrypt(data)
except ImportError:
    from cryptography.hazmat.primitives.ciphers import Cipher, algorithms, modes

    def ecb_encrypt(key, data):
        enc = Cipher(algorithms.AES(key), modes.ECB()).encryptor()
        return enc.update(data) + enc.finalize()

PNG = b'\x89PNG\r\n\x1a\n' + b'\x00' * 40
JPG = b'\xff\xd8\xff\xe0' + b'\x01' * 60
V2 = b'\x07\x08V2\x08\x07'


def make_v4_dat(plain, xor_key, head_len=32, header=V2):
    '''头部 head_len 字节走 AES-ECB（PKCS7 填充），其余为明文，最后 1 MB 做异或。'''
    head, rest = plain[:head_len], plain[head_len:]
    pad = 16 - len(head) % 16
    enc = ecb_encrypt(media.AES_KEYS[header], head + bytes([pad]) * pad)
    head_field = header + struct.pack('<H', head_len) + b'\x00' * (media.HEADER_SIZE - 8)
    tail = rest[-media.XOR_TAIL:]
    body = rest[:-media.XOR_TAIL] if len(rest) > media.XOR_TAIL else b''
    if len(rest) <= media.XOR_TAIL:
        tail = rest
    return head_field + enc + body + bytes(b ^ xor_key for b in tail)


class SniffTest(unittest.TestCase):
    def test_known_types(self):
        self.assertEqual(media.sniff_image(PNG), ('png', 'image/png'))
        self.assertEqual(media.sniff_image(JPG), ('jpg', 'image/jpeg'))
        self.assertEqual(media.sniff_image(b'GIF89a....'), ('gif', 'image/gif'))
        self.assertEqual(media.sniff_image(b'RIFF\x00\x00\x00\x00WEBPxx'), ('webp', 'image/webp'))

    def test_non_image(self):
        self.assertIsNone(media.sniff_image(b'%PDF-1.4'))
        self.assertIsNone(media.sniff_image(b'<html><script>'))
        self.assertIsNone(media.sniff_image(b''))


class DecodeDatTest(unittest.TestCase):
    def test_v4_roundtrip_small(self):
        plain = PNG + b'abcdef'
        self.assertEqual(media.decode_dat(make_v4_dat(plain, 0x5A), 0x5A), plain)

    def test_v4_xor_applies_only_to_last_megabyte(self):
        plain = PNG + bytes(range(256)) * ((media.XOR_TAIL + 5000) // 256)
        out = media.decode_dat(make_v4_dat(plain, 0x33), 0x33)
        self.assertEqual(out, plain)

    def test_v4_wrong_key_does_not_match_original(self):
        plain = PNG + b'zz' * 20
        out = media.decode_dat(make_v4_dat(plain, 0x5A), 0x00)
        self.assertNotEqual(out, plain)

    def test_legacy_single_byte_xor(self):
        for plain in (JPG, PNG, b'GIF89a' + b'\x00' * 20):
            code = 0x7B
            enc = bytes(b ^ code for b in plain)
            out = media.decode_dat(enc)
            if plain.startswith(b'GIF'):
                # 旧版解码只识别 jpg/png 头；GIF 头的两字节组合同样可由 get_code 推出，不应返回 None 以外的错误数据
                self.assertTrue(out is None or out == plain)
            else:
                self.assertEqual(out, plain)

    def test_garbage_returns_none(self):
        self.assertIsNone(media.decode_dat(b''))
        self.assertIsNone(media.decode_dat(b'\x00'))
        self.assertIsNone(media.decode_dat(V2 + b'\x00' * 3))  # 头部被截断


class SafeJoinTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name) / 'data'
        self.root.mkdir()
        (self.root / 'a.png').write_bytes(PNG)
        (Path(tmp.name) / 'secret.txt').write_text('secret')

    def test_inside_root_ok(self):
        self.assertEqual(media.safe_join(self.root, 'a.png'), (self.root / 'a.png').resolve())

    def test_traversal_and_absolute_rejected(self):
        self.assertIsNone(media.safe_join(self.root, '../secret.txt'))
        self.assertIsNone(media.safe_join(self.root, 'x/../../secret.txt'))
        outside = str((self.root.parent / 'secret.txt').resolve())
        self.assertIsNone(media.safe_join(self.root, outside))

    def test_load_image_cases(self):
        self.assertEqual(media.load_image(self.root / 'a.png'), (PNG, 'image/png'))
        self.assertIsNone(media.load_image(self.root / 'missing.png'))
        self.assertIsNone(media.load_image(self.root.parent / 'secret.txt'))  # 不是图片
        (self.root / 'x.dat').write_bytes(make_v4_dat(PNG + b'tail', 0x11))
        self.assertEqual(media.load_image(self.root / 'x.dat', 0x11), (PNG + b'tail', 'image/png'))
        (self.root / 'bad.dat').write_bytes(b'not an image at all')
        self.assertIsNone(media.load_image(self.root / 'bad.dat'))


if __name__ == '__main__':
    unittest.main()
