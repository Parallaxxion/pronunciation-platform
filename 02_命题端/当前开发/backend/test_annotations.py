"""Isolated real-HTTP annotation regression. Uses synthetic WAV, never bank.db."""
import concurrent.futures
import copy
import hashlib
import io
import json
import os
from pathlib import Path
import socket
import subprocess
import sys
import tempfile
import time
import unittest
import urllib.error
import urllib.request
import uuid
import wave

ROOT = Path(__file__).resolve().parents[1]
TOKEN = 'annotation-regression-service-token'
READER = 'annotation-regression-reader-token'


class AnnotationTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.temp = tempfile.TemporaryDirectory(prefix='annotation-')
        cls.addClassCleanup(cls.temp.cleanup)
        with socket.socket() as sock:
            sock.bind(('127.0.0.1', 0)); port = sock.getsockname()[1]
        cls.base = f'http://127.0.0.1:{port}'
        env = {**os.environ, 'ANNOTATION_DATA_DIR': cls.temp.name,
               'BANK_DB': str(Path(cls.temp.name) / 'unused-bank.db'),
               'PROPOSITION_SERVICE_TOKEN': TOKEN, 'PROPOSITION_READER_TOKEN': READER}
        cls.log = open(Path(cls.temp.name) / 'server.log', 'w', encoding='utf-8')
        cls.addClassCleanup(cls.log.close)
        cls.server = subprocess.Popen([sys.executable, '-m', 'uvicorn', 'backend.main:app',
            '--host', '127.0.0.1', '--port', str(port)], cwd=ROOT, env=env,
            stdout=cls.log, stderr=cls.log)
        def stop_server():
            if cls.server.poll() is None:
                cls.server.terminate()
            cls.server.wait(timeout=15)
        cls.addClassCleanup(stop_server)
        for _ in range(80):
            try:
                if cls.request('GET', '/api/annotations/tasks')[0] == 200:
                    return
            except (OSError, urllib.error.URLError):
                pass
            if cls.server.poll() is not None:
                cls.log.flush()
                raise RuntimeError((Path(cls.temp.name) / 'server.log').read_text(encoding='utf-8'))
            time.sleep(.1)
        cls.log.flush()
        raise RuntimeError('isolated annotation service startup timed out\n'+
            (Path(cls.temp.name) / 'server.log').read_text(encoding='utf-8'))

    @classmethod
    def tearDownClass(cls):
        pass  # Class cleanups also run when startup fails.

    @classmethod
    def request(cls, method, path, body=None, token=TOKEN, key=None, raw=None):
        headers = {'Content-Type': 'application/json'}
        if token: headers['Authorization'] = 'Bearer ' + token
        if key: headers['Idempotency-Key'] = key
        data = raw if raw is not None else json.dumps(body).encode() if body is not None else None
        req = urllib.request.Request(cls.base+path, data=data, headers=headers, method=method)
        try:
            response = urllib.request.urlopen(req, timeout=20)
        except urllib.error.HTTPError as error:
            response = error
        with response:
            value = response.read()
            if 'json' in response.headers.get('Content-Type', ''):
                value = json.loads(value)
            return response.status, value

    def create(self, errors=None, audio=True):
        buf = io.BytesIO()
        with wave.open(buf, 'wb') as wav:
            wav.setnchannels(1); wav.setsampwidth(2); wav.setframerate(16000)
            wav.writeframes(b'\0\0' * 1600)
        payload = {'source_id': 'regression', 'recording_id': str(uuid.uuid4()), 'source_version': 1,
            'speaker_id': 'synthetic-speaker', 'data_source': 'synthetic_fixture',
            'audio_sha256': hashlib.sha256(buf.getvalue()).hexdigest(),
            'question_snapshot': {'question_id': 'L1-TEST', 'question_version': '1',
                                 'content_revision': 'frozen-test-revision', 'display_text': '你好，世界。'},
            'machine': {'status': 'completed', 'model_version': 'test-fixture', 'errors': errors or []}}
        code, result = self.request('POST', '/api/v1/integration/annotation-tasks', {'items': [payload]})
        self.assertEqual(code, 200, result)
        tid = result['items'][0]['id']
        if audio:
            self.assertEqual(self.request('PUT', f'/api/annotations/tasks/{tid}/audio', raw=buf.getvalue())[0], 200)
        return tid, payload

    def body(self, annotations=None, **kwargs):
        return {'expected_version': 1, 'status': 'confirmed', 'annotator': '测试标注者',
                'annotations': annotations or [], 'confirmed_no_errors': not annotations, **kwargs}

    def save(self, tid, body, key=None):
        return self.request('PUT', f'/api/annotations/tasks/{tid}/gold', body, key=key or str(uuid.uuid4()))

    def test_privacy_and_permissions(self):
        tid, _ = self.create()
        for path in ['/api/annotations/tasks', '/api/annotations/export',
                     '/api/v1/integration/annotations', f'/api/annotations/tasks/{tid}/audio']:
            self.assertEqual(self.request('GET', path, token=None)[0], 401)
        self.assertEqual(self.request('GET', '/api/annotations/tasks', token=READER)[0], 200)
        self.assertEqual(self.request('PUT', f'/api/annotations/tasks/{tid}/gold', self.body(), token=READER)[0], 403)

    def test_eight_types_roundtrip_export_history(self):
        tid, _ = self.create()
        annotations = [
            {'id': 's', 'type': 'substitution', 'char_index': 0, 'actual': 'li3'},
            {'id': 't', 'type': 'tone', 'char_index': 0, 'actual': 'ni2'},
            {'id': 'i', 'type': 'intonation', 'char_index': 3, 'note': '陈述句句末上扬'},
            {'id': 'o', 'type': 'omission', 'char_index': 1},
            {'id': 'r', 'type': 'repetition', 'char_index': 2, 'count': 3},
            {'id': 'a', 'type': 'insertion', 'boundary_index': 0, 'actual': 'a5'},
            {'id': 'f', 'type': 'filler', 'boundary_index': 4, 'actual': '嗯'},
            {'id': 'p', 'type': 'pause', 'boundary_index': 2, 'duration_ms': 1200}]
        code, result = self.save(tid, self.body(annotations))
        self.assertEqual(code, 200, result)
        self.assertEqual(result['item']['characters'], list('你好世界'))
        self.assertEqual(result['item']['version'], 2)
        code, export = self.request('GET', '/api/annotations/export?task_id='+tid)
        self.assertEqual(code, 200)
        self.assertEqual(len(export['items'][0]['gold']['annotations']), 8)
        self.assertEqual(export['items'][0]['question_snapshot']['display_text'], '你好，世界。')
        history = self.request('GET', f'/api/annotations/tasks/{tid}/history')[1]['items']
        self.assertEqual([x['version'] for x in history], [1, 2])

    def test_prelabel_confirm_correct_reject(self):
        errors = [{'type': 'tone', 'char_index': 0, 'actual': 'ni2'},
                  {'type': 'omission', 'char_index': 1}, {'type': 'unknown', 'char_index': 999}]
        tid, _ = self.create(errors)
        task = self.request('GET', '/api/annotations/tasks/'+tid)[1]['item']
        first = task['prelabels'][0]['annotation']
        second = {**task['prelabels'][1]['annotation'], 'char_index': 2}
        self.assertEqual(self.save(tid, self.body([first, second]))[0], 422)
        body = self.body([first, second], machine_decisions={
            'machine-0': 'accepted', 'machine-1': 'corrected', 'machine-2': 'rejected'})
        code, result = self.save(tid, body)
        self.assertEqual(code, 200, result)
        self.assertEqual(result['item']['machine']['errors'], errors)

    def test_position_and_required_fields(self):
        tid, _ = self.create()
        cases = [
            {'type': 'omission', 'char_index': 4}, {'type': 'omission', 'char_index': -1},
            {'type': 'omission', 'char_index': True}, {'type': 'tone', 'char_index': 0},
            {'type': 'intonation', 'char_index': 0}, {'type': 'repetition', 'char_index': 0, 'count': 1},
            {'type': 'pause', 'boundary_index': 2, 'duration_ms': 0},
            {'type': 'insertion', 'boundary_index': 5, 'actual': 'a'},
            {'type': 'omission', 'char_index': 0, 'boundary_index': 1}]
        for value in cases:
            with self.subTest(value=value):
                self.assertEqual(self.save(tid, self.body([{'id': 'bad', **value}]))[0], 422)

    def test_empty_confirmation_and_audio_required(self):
        tid, _ = self.create()
        self.assertEqual(self.save(tid, self.body(confirmed_no_errors=False))[0], 422)
        self.assertEqual(self.save(tid, self.body())[0], 200)
        # A distinct content digest with no synchronized file cannot be confirmed.
        tid, payload = self.create(audio=False)
        payload['audio_sha256'] = '1' * 64; payload['recording_id'] += '-missing'
        result = self.request('POST', '/api/v1/integration/annotation-tasks', {'items': [payload]})[1]
        tid = result['items'][0]['id']
        self.assertEqual(self.save(tid, self.body())[0], 409)

    def test_dedup_freeze_and_batch_rollback(self):
        tid, payload = self.create()
        code, result = self.request('POST', '/api/v1/integration/annotation-tasks', {'items': [payload]})
        self.assertEqual(code, 200); self.assertFalse(result['items'][0]['created'])
        self.assertEqual(result['items'][0]['version'], 1)
        altered = copy.deepcopy(payload); altered['source_version'] = 2
        altered['question_snapshot']['display_text'] = '改过题面。'
        fresh = copy.deepcopy(payload); fresh['recording_id'] += '-rollback'
        self.assertEqual(self.request('POST', '/api/v1/integration/annotation-tasks', {'items': [fresh, altered]})[0], 409)
        self.assertEqual(self.request('GET', '/api/annotations/tasks?recording_id='+fresh['recording_id'])[1]['total'], 0)

    def test_idempotency_and_concurrent_version(self):
        tid, _ = self.create(); body = self.body(); key = str(uuid.uuid4())
        first = self.save(tid, body, key)
        self.assertEqual(first, self.save(tid, body, key))
        self.assertEqual(self.save(tid, {**body, 'note': 'different'}, key)[0], 409)
        tid, _ = self.create()
        with concurrent.futures.ThreadPoolExecutor(max_workers=2) as pool:
            codes = sorted(pool.map(lambda _: self.save(tid, self.body())[0], range(2)))
        self.assertEqual(codes, [200, 409])

    def test_draft_next_and_deleted_source(self):
        tid, payload = self.create()
        self.assertEqual(self.save(tid, self.body(status='draft'))[0], 200)
        drafts = self.request('GET', '/api/annotations/tasks?status=draft')[1]['items']
        self.assertIn(tid, [x['id'] for x in drafts])
        self.assertEqual(self.save(tid, self.body(expected_version=2))[0], 200)
        self.assertNotEqual(self.request('GET', '/api/annotations/next')[1]['item']['id'], tid)
        payload.update(source_version=2, deleted=True)
        self.assertEqual(self.request('POST', '/api/v1/integration/annotation-tasks', {'items': [payload]})[0], 200)
        self.assertEqual(self.request('GET', '/api/annotations/tasks?recording_id='+payload['recording_id'])[1]['total'], 0)
        self.assertEqual(self.request('GET', f'/api/annotations/tasks/{tid}/audio')[0], 404)
        self.assertEqual(self.save(tid, self.body(expected_version=4))[0], 409)

    def test_changes_feed_and_invalid_audio(self):
        tid, payload = self.create()
        self.assertEqual(self.request('PUT', f'/api/annotations/tasks/{tid}/audio', raw=b'bad')[0], 422)
        feed = self.request('GET', '/api/v1/integration/annotations?limit=1')[1]
        self.assertEqual(len(feed['items']), 1)
        next_page = self.request('GET', '/api/v1/integration/annotations?after='+str(feed['next_cursor']))[1]
        self.assertTrue(all(x['sequence'] > feed['next_cursor'] for x in next_page['items']))
        payload['recording_id'] += '-invalid-wav'; payload['audio_sha256'] = hashlib.sha256(b'not-wave').hexdigest()
        new_id = self.request('POST', '/api/v1/integration/annotation-tasks', {'items': [payload]})[1]['items'][0]['id']
        self.assertEqual(self.request('PUT', f'/api/annotations/tasks/{new_id}/audio', raw=b'not-wave')[0], 422)


if __name__ == '__main__':
    unittest.main(verbosity=2)
