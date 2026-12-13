"""Optional integration against actual management source (not a mock API).

python backend/test_annotation_integration.py --admin-source <backend-directory>
Requires httpx and the management shared integration/adapters.py on PYTHONPATH.
The source is copied to an isolated temporary checkout before applying extension.
"""
import argparse
import hashlib
import importlib.util
import io
import json
import os
from pathlib import Path
import shutil
import socket
import subprocess
import sys
import tempfile
import time
import unittest
import wave

from test_annotations import AnnotationTests, TOKEN

ROOT = Path(__file__).resolve().parents[1]
ADMIN = 'management-integration-test-admin-token-12345678'
VIEWER = 'management-integration-test-viewer-token-12345678'
SOURCE = ADAPTER = None


class IntegrationTests(unittest.TestCase):
    setUpClass = classmethod(AnnotationTests.setUpClass.__func__)
    tearDownClass = classmethod(AnnotationTests.tearDownClass.__func__)
    request = classmethod(AnnotationTests.request.__func__)
    create = AnnotationTests.create
    body = AnnotationTests.body

    def test_real_management_import_gold_and_permissions(self):
        if SOURCE is None:
            self.skipTest('请通过命令行指定管理端源码与共享适配器')
        import httpx
        with tempfile.TemporaryDirectory(prefix='annotation-admin-') as tmp:
            root = Path(tmp)
            target = root / '03_管理端/当前开发/backend'
            target.mkdir(parents=True)
            for path in SOURCE.glob('*.py'):
                shutil.copy2(path, target / path.name)
            shared = root / '04_接口说明/联调工具/integration'
            shared.mkdir(parents=True)
            shutil.copy2(ADAPTER, shared / 'adapters.py')
            (shared / '__init__.py').write_text('', encoding='utf-8')
            web = target.parent / 'web'; web.mkdir()
            (web / 'index.html').write_text('<p>management test shell</p>', encoding='utf-8')
            (target.parent / 'web-components').mkdir()
            spec = importlib.util.spec_from_file_location('annotation_installer', ROOT / 'scripts/install_annotation_integration.py')
            installer = importlib.util.module_from_spec(spec); spec.loader.exec_module(installer)
            installer.install(target, apply=True)
            with socket.socket() as sock:
                sock.bind(('127.0.0.1', 0)); port = sock.getsockname()[1]
            auth = root / 'auth.json'
            auth.write_text(json.dumps([{'actor': actor, 'role': role,
                'token_sha256': hashlib.sha256(token.encode()).hexdigest()}
                for actor, role, token in [('tester', 'admin', ADMIN), ('viewer', 'viewer', VIEWER)]]), encoding='utf-8')
            env = {**os.environ, 'ANNOTATION_INTEGRATION': '1', 'PROPOSITION_BASE_URL': self.base, 'PROPOSITION_SERVICE_TOKEN': TOKEN,
                   'ADMIN_AUTH_FILE': str(auth), 'ADMIN_DATA_DIR': str(root / 'management-data')}
            log = open(root / 'admin.log', 'w', encoding='utf-8')
            process = subprocess.Popen([sys.executable, '-m', 'uvicorn', 'app:create_app', '--factory',
                '--app-dir', str(target), '--port', str(port), '--host', '127.0.0.1'],
                env=env, cwd=target, stdout=log, stderr=log)
            try:
                with httpx.Client(base_url=f'http://127.0.0.1:{port}', trust_env=False, timeout=20,
                                  headers={'Authorization': 'Bearer '+ADMIN}) as client:
                    for _ in range(100):
                        try:
                            if client.get('/api/health').status_code == 200: break
                        except httpx.HTTPError: pass
                        if process.poll() is not None:
                            log.flush(); self.fail((root / 'admin.log').read_text(encoding='utf-8'))
                        time.sleep(.1)
                    buf = io.BytesIO()
                    with wave.open(buf, 'wb') as wav:
                        wav.setnchannels(1); wav.setsampwidth(2); wav.setframerate(16000)
                        wav.writeframes(b'\0\0'*3200)
                    res = client.post('/api/v1/admin/audio?variant=wav', content=buf.getvalue(),
                                      headers={'Content-Type': 'audio/wav'})
                    self.assertEqual(res.status_code, 200, res.text)
                    digest = hashlib.sha256(buf.getvalue()).hexdigest()
                    question = {'question_id': 'Q-INTEGRATION', 'question_version': '1',
                        'level': 1, 'display_text': '你好。', 'tokens': [{'c':'你','py':'ni3'}, {'c':'好','py':'hao3'}],
                        'source_content_revision': 'a'*64, 'source': 'synthetic_fixture'}
                    recording = {'recording_id': 'R-INTEGRATION', 'speaker_id': 'S-INTEGRATION',
                        'question_id': 'Q-INTEGRATION', 'practice_session_id': 'P-INTEGRATION', 'take_no': 1,
                        'recorded_at': '2026-12-08T10:00:00+08:00', 'device': {'browser': 'test-client'},
                        'question_snapshot': question, 'wav_sha256': digest, 'original_sha256': digest,
                        'data_source': 'synthetic_fixture', 'diagnosis': {'recording_id': 'R-INTEGRATION',
                        'status': 'completed', 'model_version': 'constructed-test',
                        'errors': [{'type': 'tone', 'char_index': 0, 'actual': 'ni2', 'expected': 'ni3'}]}}
                    res = client.post('/api/v1/admin/import', json={
                        'speakers': [{'speaker_id': 'S-INTEGRATION', 'nationality': '测试', 'language': '测试', 'level': 1}],
                        'questions': [question], 'recordings': [recording]}, headers={'Idempotency-Key':'annotation-test-import'})
                    self.assertEqual(res.status_code, 200, res.text)
                    # Do not trigger sync manually: verify automatic post-import polling.
                    for _ in range(60):
                        rows = client.get('/api/annotation-records?recording_id=R-INTEGRATION').json()
                        if rows.get('items') and rows['items'][0]['audio_available']: break
                        time.sleep(.1)
                    self.assertTrue(rows.get('items'), rows)
                    task = rows['items'][0]; self.assertTrue(task['audio_available'])
                    self.assertEqual(task['question_snapshot']['content_revision'], 'a'*64)
                    path = '/api/annotation-proxy/api/annotations/tasks/'+task['id']
                    self.assertEqual(client.get(path+'/audio').content, buf.getvalue())
                    html = client.get('/annotation/')
                    self.assertEqual(html.status_code, 200)
                    self.assertIn('window.ANNOTATION_API_BASE', html.text)
                    self.assertEqual(client.get('/annotation/app.mjs').status_code, 200)
                    body = self.body([task['prelabels'][0]['annotation'],
                        {'id':'repeat','type':'repetition','char_index':1,'count':3},
                        {'id':'intonation','type':'intonation','char_index':0,'note':'句末上扬'}],
                                     machine_decisions={'machine-0':'accepted'})
                    saved = client.put(path+'/gold', json=body, headers={'Idempotency-Key':'gold-from-management'})
                    self.assertEqual(saved.status_code, 200, saved.text)
                    records = client.get('/api/annotation-records?status=confirmed&recording_id=R-INTEGRATION').json()
                    self.assertEqual(records['items'][0]['gold']['annotations'][0]['actual'], 'ni2')
                    sync = client.post('/api/annotation-sync/run').json()
                    self.assertTrue(sync['ok'], sync)
                    mirrored = client.get('/api/v1/admin/annotation-tasks/R-INTEGRATION').json()
                    self.assertEqual(mirrored['status'], 'confirmed')
                    self.assertFalse(mirrored['machine_changed_since_confirmation'])
                    self.assertEqual(mirrored['gold']['annotations'][1]['repeat_count'], 2)
                    self.assertEqual(mirrored['gold']['annotations'][2]['detail'], '句末上扬')
                    self.assertEqual(mirrored['gold']['source_gold']['annotations'][1]['count'], 3)
                    exported = client.get('/api/v1/admin/annotations-export').json()
                    self.assertEqual(exported['total'], 1)
                    self.assertEqual(exported['items'][0]['origin'], 'proposition-workbench')
                    self.assertTrue(client.post('/api/annotation-sync/run').json()['ok'])
                    self.assertEqual(len(client.get('/api/v1/admin/annotations/R-INTEGRATION/history').json()['items']), 1)
                    draft = {**body, 'status':'draft', 'expected_version':saved.json()['item']['version']}
                    saved_draft = client.put(path+'/gold', json=draft, headers={'Idempotency-Key':'draft-after-confirm'}).json()
                    self.assertTrue(client.post('/api/annotation-sync/run').json()['ok'])
                    self.assertEqual(client.get('/api/v1/admin/annotations-export').json()['total'], 0)
                    confirmed = {**body, 'expected_version':saved_draft['item']['version']}
                    self.assertEqual(client.put(path+'/gold', json=confirmed, headers={'Idempotency-Key':'confirm-after-draft'}).status_code, 200)
                    self.assertTrue(client.post('/api/annotation-sync/run').json()['ok'])
                    self.assertEqual(len(client.get('/api/v1/admin/annotations/R-INTEGRATION/history').json()['items']), 2)
                    original = client.get('/api/v1/admin/recordings/R-INTEGRATION/diagnosis').json()
                    self.assertEqual(original['errors'][0]['expected'], 'ni3')
                    headers = {'Authorization':'Bearer '+VIEWER}
                    self.assertEqual(client.get('/api/annotation-records', headers=headers).status_code, 200)
                    self.assertEqual(client.put(path+'/gold', json=body, headers=headers).status_code, 403)
                    self.assertEqual(client.get('/api/annotation-proxy/api/annotations/export', headers=headers).status_code, 403)
                    self.assertEqual(client.get('/api/annotation-proxy/api/questions').status_code, 404)
                    self.assertEqual(client.get('/annotation/', headers={'Authorization':''}).status_code, 401)
                    self.assertEqual(client.get('/api/annotation-sync/status').json()['ok'], True)
            finally:
                process.terminate(); process.wait(timeout=45); log.close()


if __name__ == '__main__':
    parser = argparse.ArgumentParser()
    parser.add_argument('--admin-source', required=True, type=Path)
    parser.add_argument('--adapter', required=True, type=Path)
    args = parser.parse_args()
    SOURCE, ADAPTER = args.admin_source.resolve(), args.adapter.resolve()
    suite = unittest.TestSuite([IntegrationTests('test_real_management_import_gold_and_permissions')])
    result = unittest.TextTestRunner(verbosity=2).run(suite)
    sys.exit(not result.wasSuccessful())
