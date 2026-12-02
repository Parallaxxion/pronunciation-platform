import os
from pathlib import Path
import runpy
import socket
import sys

import pytest

BACKEND = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(BACKEND))
from deploy.preview_supervisor import check_ports_available as supervisor_check

demo_check = runpy.run_path(str(BACKEND.parent/'web/run_demo.py'))['check_ports_available']


@pytest.mark.parametrize('check', [demo_check, supervisor_check])
def test_reject_a_live_listener(check):
    with socket.socket() as listener:
        if os.name == 'posix':
            listener.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        listener.bind(('127.0.0.1', 0))
        listener.listen()
        with pytest.raises(OSError):
            check([listener.getsockname()[1]])


@pytest.mark.skipif(os.name != 'posix', reason='TIME_WAIT reuse follows POSIX listener semantics')
@pytest.mark.parametrize('check', [demo_check, supervisor_check])
def test_immediate_restart_after_server_closes_connection(check):
    with socket.socket() as listener:
        listener.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        listener.bind(('127.0.0.1', 0))
        port = listener.getsockname()[1]
        listener.listen()
        with socket.create_connection(('127.0.0.1', port), timeout=2) as client:
            connection, _ = listener.accept()
            with connection:
                connection.settimeout(2)
                connection.shutdown(socket.SHUT_WR)
                assert client.recv(1) == b''
                client.shutdown(socket.SHUT_WR)
                assert connection.recv(1) == b''
    # The server-side connection can remain in TIME_WAIT after listener close.
    check([port])
