"""Load tools must refuse real or mismatched environments before any HTTP call."""
import importlib.util
from pathlib import Path
import sys
from types import SimpleNamespace
import pytest

HERE=Path(__file__).resolve().parents[1]/'loadtest'
sys.path.insert(0,str(HERE))
from common import percentiles
from web_capacity import validate_target

def test_percentiles_small_sample_and_empty():
    assert percentiles([])['p95_ms'] is None
    assert percentiles([.3,.1,.2])=={'n':3,'p50_ms':200.0,'p95_ms':300.0,'max_ms':300.0}

@pytest.mark.parametrize('base',['https://example.com','http://127.0.0.1:8941','http://localhost:8961','http://127.0.0.1:8961/path','http://user:pw@127.0.0.1:8961','http://127.0.0.1:8961?token=x'])
def test_reject_non_test_url(base,tmp_path):
    with pytest.raises(ValueError):validate_target(base,tmp_path)

def test_launcher_port_and_directory_must_match(tmp_path,monkeypatch):
    root=tmp_path/'私有运行证据'/'web-load-test';root.mkdir(parents=True);(root/'DEMO_ONLY').write_text('test')
    cmd=['python','run_demo.py','--port','8965','--data-dir',str(root)]
    monkeypatch.setattr('web_capacity.psutil.process_iter',lambda _: [SimpleNamespace(info={'pid':42,'cmdline':cmd})])
    with pytest.raises(ValueError,match='port'):validate_target('http://127.0.0.1:8961',root)
    assert validate_target('http://127.0.0.1:8965',root)==(root,42)
    (root/'LOADTEST_STARTED').write_text('used')
    with pytest.raises(ValueError,match='Fresh'):validate_target('http://127.0.0.1:8965',root)
