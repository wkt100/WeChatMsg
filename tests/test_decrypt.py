import hmac
import os
import struct
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from memotrace.core import decrypt as d  # noqa: E402

try:
    from Crypto.Cipher import AES

    def cbc_encrypt(key, iv, data):
        return AES.new(key, AES.MODE_CBC, iv).encrypt(data)
except ImportError:
    from cryptography.hazmat.primitives.ciphers import Cipher, algorithms, modes

    def cbc_encrypt(key, iv, data):
        enc = Cipher(algorithms.AES(key), modes.CBC(iv)).encryptor()
        return enc.update(data) + enc.finalize()

KEY = 'ab' * 32
DATA = d.PAGE_SIZE - d.RESERVE  # 每页有效数据 4016 字节


def make_plain_pages(count):
    pages = []
    for n in range(count):
        body = os.urandom(DATA)
        if n == 0:
            body = d.SQLITE_HEADER + body[16:]
        pages.append(body)
    return pages


def encrypt_pages(key_hex, plain_pages, zero_pages=()):
    salt = os.urandom(d.SALT_SIZE)
    key, mac_key = d.derive_keys(key_hex, salt)
    out = []
    for n, plain in enumerate(plain_pages, 1):
        if n in zero_pages:
            out.append(b'\x00' * d.PAGE_SIZE)
            continue
        first = n == 1
        iv = os.urandom(d.IV_SIZE)
        ct = cbc_encrypt(key, iv, plain[16:] if first else plain)
        mac = hmac.new(mac_key, ct + iv, 'sha512')
        mac.update(struct.pack('<I', n))
        page = (salt if first else b'') + ct + iv + mac.digest()
        assert len(page) == d.PAGE_SIZE
        out.append(page)
    return b''.join(out)


class DecryptTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)

    def write_src(self, data, name='a.db'):
        path = self.root / name
        path.write_bytes(data)
        return path

    def assert_clean(self, dst):
        self.assertFalse(dst.exists())
        self.assertFalse(dst.with_name(dst.name + '.part').exists())

    def test_roundtrip_with_zero_page_in_middle(self):
        plain = make_plain_pages(5)
        src = self.write_src(encrypt_pages(KEY, plain, zero_pages={3}))
        dst = self.root / 'out' / 'a.db'
        res = d.decrypt_file(KEY, src, dst, verify_all=True)
        self.assertTrue(res.ok, res.error)
        self.assertEqual(res.pages, 5)
        out = dst.read_bytes()
        self.assertEqual(len(out), 5 * d.PAGE_SIZE)
        for i in range(5):
            page = out[i * d.PAGE_SIZE:(i + 1) * d.PAGE_SIZE]
            if i == 2:
                self.assertEqual(page, b'\x00' * d.PAGE_SIZE)  # 零页保留，后面的页没有被截断
            else:
                self.assertEqual(page[:DATA], plain[i])
        self.assertFalse(dst.with_name('a.db.part').exists())

    def test_spans_multiple_read_batches(self):
        count = d.BATCH_PAGES + 7
        plain = make_plain_pages(count)
        src = self.write_src(encrypt_pages(KEY, plain))
        res = d.decrypt_file(KEY, src, self.root / 'big.db', verify_all=True)
        self.assertTrue(res.ok, res.error)
        out = (self.root / 'big.db').read_bytes()
        self.assertEqual(out[-d.PAGE_SIZE:][:DATA], plain[-1])

    def test_wrong_key_fails_cleanly_without_leaking_key(self):
        src = self.write_src(encrypt_pages(KEY, make_plain_pages(3)))
        dst = self.root / 'bad.db'
        res = d.decrypt_file('cd' * 32, src, dst)
        self.assertFalse(res.ok)
        self.assertIn('KeyMismatch', res.error)
        self.assertNotIn('cd' * 32, res.error)
        self.assert_clean(dst)

    def test_invalid_key_string(self):
        src = self.write_src(encrypt_pages(KEY, make_plain_pages(2)))
        res = d.decrypt_file('zz', src, self.root / 'x.db')
        self.assertFalse(res.ok)
        self.assert_clean(self.root / 'x.db')

    def test_tampered_page_detected_only_when_verifying(self):
        data = bytearray(encrypt_pages(KEY, make_plain_pages(4)))
        data[2 * d.PAGE_SIZE + 100] ^= 0xFF  # 篡改第 3 页密文
        src = self.write_src(bytes(data))
        strict = self.root / 'strict.db'
        res = d.decrypt_file(KEY, src, strict, verify_all=True)
        self.assertFalse(res.ok)
        self.assertIn('第 3 页', res.error)
        self.assert_clean(strict)
        self.assertTrue(d.decrypt_file(KEY, src, self.root / 'lax.db').ok)

    def test_truncated_and_empty_files(self):
        full = encrypt_pages(KEY, make_plain_pages(3))
        for name, data in (('trunc.db', full[:-100]), ('tiny.db', full[:50]), ('empty.db', b'')):
            dst = self.root / ('out_' + name)
            res = d.decrypt_file(KEY, self.write_src(data, name), dst)
            self.assertFalse(res.ok, name)
            self.assert_clean(dst)

    def test_decrypt_dir_keeps_structure_and_reports_per_file(self):
        src_dir = self.root / 'src'
        (src_dir / 'message').mkdir(parents=True)
        (src_dir / 'message' / 'message_0.db').write_bytes(encrypt_pages(KEY, make_plain_pages(3)))
        (src_dir / 'contact.db').write_bytes(encrypt_pages('cd' * 32, make_plain_pages(2)))  # 密钥不同
        (src_dir / 'notes.txt').write_text('ignore me')
        results = d.decrypt_dir(KEY, src_dir, self.root / 'dst', workers=1)
        by_name = {Path(r.src).name: r for r in results}
        self.assertEqual(set(by_name), {'message_0.db', 'contact.db'})
        self.assertTrue(by_name['message_0.db'].ok)
        self.assertFalse(by_name['contact.db'].ok)
        self.assertTrue((self.root / 'dst' / 'message' / 'message_0.db').exists())
        self.assertFalse((self.root / 'dst' / 'contact.db').exists())


if __name__ == '__main__':
    unittest.main()
