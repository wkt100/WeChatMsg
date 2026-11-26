import csv
from io import BytesIO, StringIO
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from zipfile import ZipFile

from fastapi.testclient import TestClient
from memotrace.server.app import create_app


class BatchExportTest(unittest.TestCase):
    def test_archive_scope_dates_and_format(self):
        with tempfile.TemporaryDirectory() as directory:
            demo = Path(__file__).with_name('make_demo.py')
            subprocess.run([sys.executable, str(demo), directory], check=True, stdout=subprocess.DEVNULL)
            with TestClient(create_app(directory, 'wxid_me')) as client:
                origin = {'Origin': 'http://testserver'}
                response = client.post('/api/export/batch/csv', data={'scope': 'all'}, headers=origin)
                self.assertEqual(response.status_code, 200, response.text if response.status_code != 200 else '')
                with ZipFile(BytesIO(response.content)) as archive:
                    self.assertEqual(len(archive.namelist()), 3)
                    large = next(name for name in archive.namelist() if 'wxid_big' in name)
                    self.assertEqual(len(list(csv.DictReader(StringIO(archive.read(large).decode('utf-8-sig'))))), 1000)
                response = client.post('/api/export/batch/csv', data={'scope': 'selected', 'username': 'wxid_big',
                                       'start': '1700003000', 'end': '1700003000'}, headers=origin)
                self.assertEqual(response.status_code, 200)
                with ZipFile(BytesIO(response.content)) as archive:
                    self.assertEqual(len(archive.namelist()), 1)
                    content = archive.read(archive.namelist()[0]).decode('utf-8-sig')
                    self.assertEqual([row['内容'] for row in csv.DictReader(StringIO(content))], ['长会话第 1 条'])
                response = client.post('/api/export/batch/json', data={'scope': 'all'}, headers=origin)
                self.assertEqual(response.status_code, 200)
                with ZipFile(BytesIO(response.content)) as archive:
                    self.assertEqual(len(archive.namelist()), 2)
                    self.assertTrue(all(isinstance(json.loads(archive.read(name)), list) for name in archive.namelist()))
                self.assertEqual(client.post('/api/export/batch/csv', data={'scope': 'all'},
                                             headers={'Origin': 'https://example.test'}).status_code, 403)
