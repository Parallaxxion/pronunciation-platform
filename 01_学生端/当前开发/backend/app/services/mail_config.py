"""Validate mail settings without connecting, sending, or exposing their values."""
import re
from email.utils import parseaddr
from urllib.parse import urlsplit

SMTP_KEYS = frozenset({'SMTP_HOST', 'SMTP_PORT', 'SMTP_USER', 'SMTP_PASSWORD', 'SMTP_FROM'})
MAIL_KEYS = SMTP_KEYS | {'EMAIL_VERIFICATION_REQUIRED', 'EMAIL_VERIFICATION_PATH'}


def verification_path(value):
    if not isinstance(value, str):
        raise ValueError('邮件验证页面路径无效')
    parsed = urlsplit(value)
    if (not value.startswith('/') or value.startswith('//') or parsed.scheme or parsed.netloc
            or parsed.query or parsed.fragment or any(c.isspace() or c == '\\' or ord(c) < 32 for c in value)
            or '..' in value.split('/')):
        raise ValueError('邮件验证页面路径无效')
    return value


def smtp_settings(env, strict=False):
    host = env.get('SMTP_HOST', '')
    port = env.get('SMTP_PORT', '' if strict else '587')
    username = env.get('SMTP_USER', '')
    password = env.get('SMTP_PASSWORD', '')
    sender = env.get('SMTP_FROM', '') or ('' if strict else username)
    if not all(isinstance(value, str) for value in (host, port, username, password, sender)):
        raise ValueError('邮件配置值必须是字符串')
    host = host.strip()
    if not host or not re.fullmatch(r'[A-Za-z0-9](?:[A-Za-z0-9.-]*[A-Za-z0-9])?', host):
        raise ValueError('邮件服务器配置无效')
    if port not in {'465', '587'}:
        raise ValueError('邮件端口须为465或587，分别使用TLS或STARTTLS')
    if (strict and (not username.strip() or not password)) or bool(username) != bool(password):
        raise ValueError('邮件账户或授权码未完整配置')
    if any(c in username + sender for c in '\r\n\x00') or '\x00' in password:
        raise ValueError('邮件配置包含无效字符')
    # A plain mailbox keeps the public From header unambiguous; no display names.
    address = parseaddr(sender)[1]
    if sender != address or not re.fullmatch(r'[^\s@<>]+@[^\s@<>]+\.[^\s@<>]+', sender):
        raise ValueError('发件邮箱配置无效')
    return {'SMTP_HOST': host, 'SMTP_PORT': port, 'SMTP_USER': username,
            'SMTP_PASSWORD': password, 'SMTP_FROM': sender}


def require_mail_origin(origin):
    parsed = urlsplit(origin)
    if (parsed.username or parsed.password or parsed.query or parsed.fragment or parsed.path not in {'', '/'}
            or not parsed.hostname or parsed.scheme not in {'http', 'https'}
            or (parsed.scheme == 'http' and parsed.hostname not in {'127.0.0.1', 'localhost', '::1'})):
        raise ValueError('真实邮件验证须使用HTTPS入口或本机回环演示入口')
