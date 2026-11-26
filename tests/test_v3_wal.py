import hashlib
import hmac
import struct
import tempfile
import unittest
from pathlib import Path

from memotrace.core.v3_wal import PAGE_SIZE, _checksum, merge_v3_wal
from tests.test_decrypt import cbc_encrypt


class V3WalTest(unittest.TestCase):
    def test_merge_applies_last_commit_and_ignores_pending_frames(self):
        password = '43' * 32
        salt = bytes(range(16))
        key = hashlib.pbkdf2_hmac('sha1', bytes.fromhex(password), salt, 64000, 32)
        mac_key = hashlib.pbkdf2_hmac('sha1', key, bytes(value ^ 0x3a for value in salt), 2, 32)
        header = struct.pack('>6I', 0x377f0682, 3007000, PAGE_SIZE, 0, 4, 5)
        state = _checksum(header, '<')
        records = [header + struct.pack('>2I', *state)]
        for page, commit, marker in ((2, 2, b'A'), (2, 2, b'B'), (2, 0, b'C')):
            iv = b'i' * 16
            cipher = cbc_encrypt(key, iv, marker * (PAGE_SIZE - 48))
            mac = hmac.digest(mac_key, cipher + iv + struct.pack('<I', page), 'sha1')
            body = cipher + iv + mac + b'\0' * 12
            prefix = struct.pack('>2I', page, commit)
            state = _checksum(body, '<', _checksum(prefix, '<', state))
            records.append(prefix + struct.pack('>4I', 4, 5, *state) + body)
        with tempfile.TemporaryDirectory() as directory:
            source, target = (Path(directory) / name for name in ('encrypted.db', 'copy.db'))
            source.write_bytes(salt)
            source.with_suffix('.db-wal').write_bytes(b''.join(records))
            target.write_bytes(b'X' * PAGE_SIZE * 2)
            merge_v3_wal(source, target, password)
            data = target.read_bytes()
            self.assertEqual(len(data), PAGE_SIZE * 2)
            self.assertEqual(data[:PAGE_SIZE], b'X' * PAGE_SIZE)
            self.assertEqual(data[PAGE_SIZE:-48], b'B' * (PAGE_SIZE - 48))
            self.assertEqual(source.read_bytes(), salt)
