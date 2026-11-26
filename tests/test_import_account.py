import sqlite3
import tempfile
import unittest
from contextlib import closing
from pathlib import Path
from unittest.mock import patch

from memotrace.core.import_account import ImportFailed, import_account

MODULE = 'memotrace.core.import_account'


class ImportAccountTest(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name)
        self.account = self.root / 'account'
        self.output = self.root / 'export' / 'database'

    def seed(self, *paths):
        for relative in paths:
            path = self.account / relative
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(b'original ciphertext')

    @staticmethod
    def simulate_decrypt(key, source, destination, version):
        if source.name == 'contact.db':
            destination.write_bytes(b'unusable optional database')
            return False
        with closing(sqlite3.connect(destination)) as database:
            database.execute('CREATE TABLE imported (id INTEGER)')
        return True

    def test_v4_preserves_layout_and_skips_optional_failure(self):
        self.seed('db_storage/session/session.db', 'db_storage/message/message_0.db', 'db_storage/contact/contact.db')
        with patch(f'{MODULE}.detect_account', return_value=('wxid_demo', 'ab' * 32)) as detect, \
                patch(f'{MODULE}._decrypt_one', side_effect=self.simulate_decrypt):
            output, wxid, warnings = import_account(self.account, self.output, 4)
        detect.assert_called_once_with((self.account / 'db_storage').resolve(), 4)
        self.assertEqual((output, wxid), (self.output, 'wxid_demo'))
        self.assertEqual([Path(warning).as_posix() for warning in warnings], ['contact/contact.db'])
        self.assertTrue((output / 'message/message_0.db').is_file())
        self.assertFalse((output / 'contact/contact.db').exists())
        self.assertEqual((self.account / 'db_storage/session/session.db').read_bytes(), b'original ciphertext')

    def test_v3_flattens_multi_shards(self):
        self.seed('Msg/MicroMsg.db', 'Msg/Multi/MSG0.db')
        with patch(f'{MODULE}.detect_account', return_value=('wxid_demo', 'ab' * 32)), \
                patch(f'{MODULE}._decrypt_one', side_effect=self.simulate_decrypt):
            output, _, _ = import_account(self.account / 'Msg', self.output, 3)
        self.assertTrue((output / 'MSG0.db').is_file())
        self.assertFalse((output / 'Multi').exists())

    def test_required_failure_does_not_publish_partial_output(self):
        self.seed('db_storage/session/session.db', 'db_storage/message/message_0.db')
        with patch(f'{MODULE}.detect_account', return_value=('wxid_demo', 'ab' * 32)), \
                patch(f'{MODULE}._decrypt_one', return_value=False):
            with self.assertRaises(ImportFailed):
                import_account(self.account, self.output, 4)
        self.assertFalse(self.output.exists())
        self.assertEqual(list(self.output.parent.iterdir()), [])

    def test_rejects_existing_output_and_output_inside_account(self):
        self.seed('db_storage/session/session.db', 'db_storage/message/message_0.db')
        self.output.mkdir(parents=True)
        for output in (self.output, self.account / 'new'):
            with self.subTest(output=output), self.assertRaises(ImportFailed):
                import_account(self.account, output, 4)
