"""Run actual web UI against isolated service. Requires Node Playwright + installed Edge."""
import os
from pathlib import Path
import subprocess
import unittest
from test_annotations import AnnotationTests, TOKEN

ROOT = Path(__file__).resolve().parents[1]


class BrowserTests(unittest.TestCase):
    setUpClass = classmethod(AnnotationTests.setUpClass.__func__)
    tearDownClass = classmethod(AnnotationTests.tearDownClass.__func__)
    request = classmethod(AnnotationTests.request.__func__)
    create = AnnotationTests.create

    def test_workbench(self):
        if not os.environ.get('NODE_PATH'):
            self.skipTest('需要 Node Playwright 的 NODE_PATH 和已安装浏览器')
        tid, payload = self.create([{'type':'tone', 'char_index':0, 'actual':'ni2'}])
        self.create()
        env = {**os.environ, 'TEST_BASE':self.base, 'TEST_TOKEN':TOKEN,
               'TEST_RECORDING': payload['recording_id'], 'TEST_TASK':tid,
               'TEST_SCREENSHOTS':str(ROOT / '.annotation-test/screenshots')}
        subprocess.run(['node', str(ROOT / 'frontend/annotation/browser.test.cjs')],
                       cwd=ROOT, env=env, check=True, timeout=120)


if __name__ == '__main__':
    suite = unittest.TestSuite([BrowserTests('test_workbench')])
    result = unittest.TextTestRunner(verbosity=2).run(suite)
    raise SystemExit(not result.wasSuccessful())
