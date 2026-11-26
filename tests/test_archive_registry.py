import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from memotrace.core.archive_registry import Archive, DAY, RETRY, backup, due, load_registry, save_registry
from memotrace.core.import_account import ImportFailed, import_account


class ArchiveRegistryTest(unittest.TestCase):
    def test_migrate_and_keep_multiple_profiles(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / 'launcher.json'
            path.write_text(json.dumps({'archive': 'first', 'me': 'one', 'version': 3, 'source': 'raw'}))
            profiles, first = load_registry(path)
            self.assertEqual(profiles[first], Archive('first', 'one', 3, source='raw'))
            profiles['second'] = Archive('second', 'two', 4)
            save_registry(path, profiles, 'second')
            self.assertEqual(load_registry(path), (profiles, 'second'))

    def test_due_requires_opt_in_and_respects_retry_interval(self):
        profile = Archive('archive', 'one', 3, source='raw', backup_dir='backup', automatic=True, configured_at=100)
        self.assertFalse(due(profile, 100 + DAY - 1))
        self.assertTrue(due(profile, 100 + DAY))
        self.assertFalse(due(profile, 100 + DAY + RETRY - 1, 100 + DAY))
        self.assertTrue(due(profile, 100 + DAY + RETRY, 100 + DAY))
        self.assertFalse(due(Archive('archive', 'one', 3), 100 + DAY))

    def test_backup_keeps_previous_archive_and_validates_owner(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            original = root / 'original'
            original.mkdir()
            profile = Archive(str(original), 'one', 3, str(root / 'raw'), backup_dir=str(root / 'backups'))
            identifier = 'a' * 32
            with patch('memotrace.core.archive_registry.import_account', side_effect=ImportFailed('wrong account')) as run:
                with self.assertRaises(ImportFailed):
                    backup(profile, identifier)
                self.assertEqual(run.call_args.kwargs['expected_wxid'], 'one')
            self.assertTrue(original.is_dir())
            with patch('memotrace.core.archive_registry.import_account', return_value=(root / 'new', 'one', [])):
                updated, warnings = backup(profile, identifier)
            self.assertEqual(updated.archive, str(root / 'new'))
            self.assertGreater(updated.last_backup, 0)
            self.assertEqual(warnings, [])
            self.assertTrue(original.is_dir())

    def test_import_rejects_mismatched_account_before_creating_output(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            source = root / 'account' / 'Msg'
            source.mkdir(parents=True)
            for name in ('MicroMsg.db', 'MSG0.db'):
                (source / name).touch()
            output = root / 'backup' / 'snapshot'
            with patch('memotrace.core.import_account.detect_account', return_value=('other', 'ab' * 32)):
                with self.assertRaises(ImportFailed):
                    import_account(source, output, 3, expected_wxid='one')
            self.assertFalse(output.parent.exists())
