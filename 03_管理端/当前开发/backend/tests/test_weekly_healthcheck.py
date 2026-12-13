import runpy
from pathlib import Path
import pytest

validate = runpy.run_path(str(Path(__file__).resolve().parents[1]/'deploy/weekly_healthcheck.py'))['checked_base']

@pytest.mark.parametrize('value', ['http://example.org', 'https://name:secret@example.org',
                                  'https://example.org/?token=bad', 'https://example.org/x'])
def test_unsafe_credential_destinations_rejected(value):
    with pytest.raises(ValueError):
        validate(value)

def test_secure_remote_and_local_origins():
    assert validate('https://example.org/') == 'https://example.org'
    assert validate('http://127.0.0.1:18961') == 'http://127.0.0.1:18961'
