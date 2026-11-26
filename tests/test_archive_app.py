import shutil
import sqlite3
import subprocess
import sys
import tempfile
import unittest
from contextlib import closing
from io import BytesIO
from pathlib import Path
from zipfile import ZipFile

from fastapi.testclient import TestClient

from memotrace.core.archive_registry import Archive
from memotrace.server.archive_app import create_archive_app


class ArchiveAppTest(unittest.TestCase):
    def test_saved_archives_switch_without_crossing_data(self):
        with tempfile.TemporaryDirectory() as directory:
            first, second = (Path(directory) / name for name in ('first', 'second'))
            for folder in (first, second):
                subprocess.run([sys.executable, str(Path(__file__).with_name('make_demo.py')), str(folder)],
                               check=True, stdout=subprocess.DEVNULL)
            with closing(sqlite3.connect(second / 'session' / 'session.db')) as database, database:
                database.execute("DELETE FROM SessionTable WHERE username != 'wxid_big'")
            profiles = {
                'a': Archive(str(first), 'wxid_me', 4, name='First'),
                'b': Archive(str(second), 'wxid_me', 4, name='Second'),
            }
            origin = 'http://127.0.0.1:8765'
            with TestClient(create_archive_app(lambda: profiles, 'a'), base_url=origin) as client:
                landing = client.get('/')
                self.assertEqual(landing.url.path, '/archive/a/')
                self.assertIn('archives-dialog', landing.text)
                self.assertEqual(client.get('/api/archives').json(), [
                    {'id': 'a', 'name': 'First', 'version': 4, 'active': True, 'snapshots': []},
                    {'id': 'b', 'name': 'Second', 'version': 4, 'active': False, 'snapshots': []},
                ])
                snapshot_dir = Path(directory) / 'snap'
                shutil.copytree(second, snapshot_dir)
                profiles['b'] = Archive(str(second), 'wxid_me', 4, name='Second',
                                        previous_archives=(str(snapshot_dir),))
                listing = client.get('/api/archives').json()
                snap_id = listing[1]['snapshots'][0]['id']
                self.assertTrue(snap_id.startswith('snapshot-'))
                self.assertEqual(client.get(f'/archive/{snap_id}/').status_code, 200)
                self.assertEqual(len(client.get('/archive/a/api/conversations').json()), 3)
                self.assertEqual([item['username'] for item in client.get('/archive/b/api/conversations').json()],
                                 ['wxid_big'])
                response = client.post('/archive/b/api/export/batch/csv', data={'scope': 'all'}, headers={'Origin': origin})
                self.assertEqual(response.status_code, 200)
                with ZipFile(BytesIO(response.content)) as archive:
                    self.assertEqual(archive.namelist(), ['0001-wxid_big.csv'])
                profiles['a'] = Archive(str(second), 'wxid_me', 4, name='Updated')
                self.assertEqual(len(client.get('/archive/a/api/conversations').json()), 1)
                self.assertEqual(client.get('/archive/missing/').status_code, 404)
                self.assertEqual(client.get('/api/archives', headers={'Host': 'example.test'}).status_code, 400)
