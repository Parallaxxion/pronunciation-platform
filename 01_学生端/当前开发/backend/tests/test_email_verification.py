"""No messages are sent: SMTP doubles verify transport and registration boundaries."""
import json
import os
from pathlib import Path
import runpy
import smtplib
import ssl
import subprocess
import sys
from urllib.parse import urlsplit

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, select
from sqlalchemy.orm import sessionmaker

from app.database import Base
from app.models import EmailVerificationToken, User
from app.routes import auth
from app.services.mail_config import MAIL_KEYS, require_mail_origin, smtp_settings, verification_path


SOURCE = Path(__file__).resolve().parents[2]
REPO = SOURCE.parents[1]
LAUNCHER = REPO / '03_管理端/当前开发/web/run_demo.py'
MAIL = {'SMTP_HOST': 'smtp.example.org', 'SMTP_PORT': '465', 'SMTP_USER': 'sender@example.org',
        'SMTP_PASSWORD': 'unit-test-not-a-real-credential', 'SMTP_FROM': 'sender@example.org'}
REGISTRATION = {'email': 'student@example.org', 'password': 'UnitTest-password-123',
                'nationality': '测试', 'native_language': '测试', 'chinese_level': 1, 'consent': True}


@pytest.fixture
def client_db(tmp_path, monkeypatch):
    for key in set(os.environ) | MAIL_KEYS:
        if key.startswith('SMTP_') or key in MAIL_KEYS:
            monkeypatch.delenv(key, raising=False)
    monkeypatch.setattr(auth, 'PUBLIC_BASE_URL', 'http://127.0.0.1:18766')
    monkeypatch.setattr(auth, 'APP_ENV', 'development')
    engine = create_engine(f'sqlite:///{tmp_path / "mail.db"}', connect_args={'check_same_thread': False})
    Base.metadata.create_all(engine)
    session = sessionmaker(bind=engine)
    monkeypatch.setattr(auth, 'SessionLocal', session)
    app = FastAPI()
    app.include_router(auth.router)
    with TestClient(app, client=('127.0.0.1', 50000)) as client:
        yield client, session
    engine.dispose()


def mail_mode(monkeypatch, port='465'):
    for key, value in {**MAIL, 'SMTP_PORT': port, 'EMAIL_VERIFICATION_REQUIRED': '1',
                       'EMAIL_VERIFICATION_PATH': '/blue/'}.items():
        monkeypatch.setenv(key, value)


def smtp_double(monkeypatch, fail=False):
    events, messages = [], []
    class SMTP:
        def __init__(self, host, port, timeout, context=None):
            assert host == MAIL['SMTP_HOST'] and timeout == 15
            if port == 465:
                assert context.check_hostname and context.verify_mode == ssl.CERT_REQUIRED
            else:
                assert port == 587 and context is None
            events.append(('connect', port))
        def __enter__(self):return self
        def __exit__(self, *args):pass
        def starttls(self, context):
            assert context.check_hostname and context.verify_mode == ssl.CERT_REQUIRED
            events.append(('tls',))
        def login(self, user, password):
            assert user == MAIL['SMTP_USER'] and password == MAIL['SMTP_PASSWORD']
            events.append(('login',))
            if fail:
                raise smtplib.SMTPAuthenticationError(535, MAIL['SMTP_PASSWORD'].encode())
        def send_message(self, message):messages.append(message)
    monkeypatch.setattr(auth.smtplib, 'SMTP_SSL', SMTP)
    monkeypatch.setattr(auth.smtplib, 'SMTP', SMTP)
    return events, messages


@pytest.mark.parametrize('port', ['465', '587'])
def test_real_mode_register_verify_login_without_http_token(client_db, monkeypatch, port):
    client, session = client_db
    mail_mode(monkeypatch, port)
    events, messages = smtp_double(monkeypatch)
    result = client.post('/api/auth/register', json=REGISTRATION)
    assert result.status_code == 201 and set(result.json()) == {'message'}
    assert len(messages) == 1
    link = next(line for line in messages[0].get_content().splitlines() if line.startswith('http'))
    assert link.startswith('http://127.0.0.1:18766/blue/#verify=')
    token = urlsplit(link).fragment.removeprefix('verify=')
    assert token not in result.text and MAIL['SMTP_PASSWORD'] not in result.text
    assert messages[0]['From'] == MAIL['SMTP_FROM']
    assert events == [('connect', int(port)), *([('tls',)] if port == '587' else []), ('login',)]
    credentials = {key: REGISTRATION[key] for key in ('email', 'password')}
    assert client.post('/api/auth/login', json=credentials).json()['code'] == 'EMAIL_UNVERIFIED'
    with session() as db:
        record = db.scalar(select(EmailVerificationToken))
        assert record.token_hash == auth.hash_token(token) and record.token_hash != token
    assert client.post('/api/auth/verify-email', json={'token': token}).status_code == 200
    assert client.post('/api/auth/verify-email', json={'token': token}).status_code == 400
    assert client.post('/api/auth/login', json=credentials).status_code == 200


def test_failed_smtp_rolls_back_registration_without_secret_or_dev_link(client_db, monkeypatch):
    client, session = client_db
    mail_mode(monkeypatch)
    smtp_double(monkeypatch, fail=True)
    response = client.post('/api/auth/register', json=REGISTRATION)
    assert response.status_code == 503
    assert 'dev_verify_url' not in response.text and MAIL['SMTP_PASSWORD'] not in response.text
    with session() as db:
        assert db.scalar(select(User)) is None
        assert db.scalar(select(EmailVerificationToken)) is None


def test_required_mode_missing_config_never_falls_back(client_db, monkeypatch):
    client, session = client_db
    monkeypatch.setenv('EMAIL_VERIFICATION_REQUIRED', '1')
    response = client.post('/api/auth/register', json=REGISTRATION)
    assert response.status_code == 503 and 'dev_verify_url' not in response.text
    with session() as db:
        assert db.scalar(select(User)) is None


def test_default_local_development_still_returns_local_verification_link(client_db):
    client, _ = client_db
    response = client.post('/api/auth/register', json=REGISTRATION)
    assert response.status_code == 201
    assert response.json()['dev_verify_url'].startswith('http://127.0.0.1:18766/static/auth.html#verify=')


def test_private_config_is_authoritative_and_other_services_get_no_smtp(tmp_path):
    launcher = runpy.run_path(str(LAUNCHER))
    private = tmp_path / 'mail.json'
    private.write_text(json.dumps(MAIL), encoding='utf-8')
    private.chmod(0o600)
    inherited = {**MAIL, 'SMTP_OTHER_SECRET': 'not-for-other-services', 'PATH': '/example',
                 'EMAIL_VERIFICATION_REQUIRED': '1', 'EMAIL_VERIFICATION_PATH': '/blue/'}
    result = launcher['email_environment'](True, private, SOURCE, inherited)
    assert result == {**MAIL, 'EMAIL_VERIFICATION_REQUIRED': '1', 'EMAIL_VERIFICATION_PATH': '/blue/'}
    assert launcher['without_mail_settings'](inherited) == {'PATH': '/example'}
    assert launcher['email_environment'](False, None, SOURCE, inherited) == {}
    private.write_text(json.dumps({key: val for key, val in MAIL.items() if key != 'SMTP_PASSWORD'}))
    with pytest.raises(SystemExit):
        launcher['email_environment'](True, private, SOURCE, inherited)


@pytest.mark.skipif(os.name != 'posix', reason='POSIX filesystem permissions')
def test_private_config_rejects_shared_permissions_and_symlink(tmp_path):
    launcher = runpy.run_path(str(LAUNCHER))
    private = tmp_path / 'mail.json'
    private.write_text(json.dumps(MAIL))
    private.chmod(0o644)
    with pytest.raises(SystemExit):launcher['email_environment'](True, private, SOURCE, {})
    private.chmod(0o600)
    link = tmp_path / 'linked.json'
    link.symlink_to(private)
    with pytest.raises(SystemExit):launcher['email_environment'](True, link, SOURCE, {})


def test_launcher_missing_mail_config_fails_before_creating_data(tmp_path):
    launcher = runpy.run_path(str(LAUNCHER))
    env = launcher['without_mail_settings'](os.environ)
    target = tmp_path / 'must-not-exist'
    response = subprocess.run([sys.executable, str(LAUNCHER), '--data-dir', str(target),
                               '--enable-email-verification'], env=env, capture_output=True, text=True)
    assert response.returncode != 0 and not target.exists()
    assert '真实邮件配置不完整' in response.stderr
    assert MAIL['SMTP_PASSWORD'] not in response.stderr


@pytest.mark.parametrize('changes', [{'SMTP_PORT': '25'}, {'SMTP_PASSWORD': ''},
                                    {'SMTP_FROM': 'sender@example.org\r\nBcc: other@example.org'},
                                    {'SMTP_HOST': 'smtp://example.org'}])
def test_invalid_mail_configuration_is_rejected(changes):
    with pytest.raises(ValueError):smtp_settings({**MAIL, **changes}, strict=True)


@pytest.mark.parametrize('value', ['//external.example/','/blue/#anything', '/blue/../', '/blue/\x00'])
def test_email_verification_destination_stays_on_site(value):
    with pytest.raises(ValueError):verification_path(value)


def test_mail_origin_requires_https_except_local_demo():
    require_mail_origin('https://speech.example.org')
    require_mail_origin('http://127.0.0.1:18766')
    with pytest.raises(ValueError):require_mail_origin('http://speech.example.org')
