from pathlib import Path
import runpy

import pytest

copy_source = runpy.run_path(str(Path(__file__).resolve().parents[2]/'web/run_demo.py'))['copy_source']


def test_test_cache_does_not_block_unchanged_source_restart(tmp_path):
    source, target = tmp_path/'source', tmp_path/'target'
    source.mkdir()
    (source/'main.py').write_text('original source')
    copy_source(source, target)
    manifest = (target/'.source-manifest.json').read_bytes()
    for folder in ['.pytest_cache', '__pycache__', '.mypy_cache', '.ruff_cache']:
        (source/folder).mkdir()
        (source/folder/'generated').write_text('temporary')
    (source/'private.db').write_text('private')
    (source/'.env').write_text('private')
    copy_source(source, target)
    assert (target/'.source-manifest.json').read_bytes() == manifest
    other = tmp_path/'fresh'
    copy_source(source, other)
    assert set(p.name for p in other.iterdir()) == {'main.py', '.source-manifest.json'}


def test_real_source_change_still_rejected_without_overwrite(tmp_path):
    source, target = tmp_path/'source', tmp_path/'target'
    source.mkdir()
    (source/'main.py').write_text('original')
    copy_source(source, target)
    (source/'main.py').write_text('new version')
    with pytest.raises(SystemExit, match='源码版本改变'):
        copy_source(source, target)
    assert (target/'main.py').read_text() == 'original'
