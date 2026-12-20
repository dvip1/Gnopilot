"""Display-only local MCP server and per-launcher receiver. No GTK or file tools.

The session credential only selects a private endpoint. Agents may forward it.
A fresh turn tag scopes late replies, not trust in an agent. Results are always
plain text data and are delivered only after successful foreground completion.
"""
import json
import os
from pathlib import Path
import re
import secrets
import socket
import sys
import tempfile
import threading
import time

try:
    from .doctor import VERSION
except ImportError:
    VERSION = os.environ.get('LAUNCHER_VERSION', '1')

LIMIT = 65536
HINT = ('\n\n[For one optional local visual use launcher_display with turn {turn}. '
        'If unavailable, answer normally. Do not repeat the turn code.]')
SUFFIX = re.compile(re.escape(HINT).replace(re.escape('{turn}'), '[a-f0-9]{32}') + r'\Z')
TOOL = {
    'name': 'launcher_display',
    'description': 'Queue a plain visual for this reply. Use a header row for tables and bars, '
                   'two columns with nonnegative numeric strings for bars, one column for steps.',
    'inputSchema': {
        'type': 'object', 'additionalProperties': False,
        'properties': {
            'turn': {'type': 'string', 'pattern': '^[a-f0-9]{32}$'},
            'kind': {'enum': ['table', 'bars', 'steps']},
            'rows': {'type': 'array', 'minItems': 1, 'maxItems': 20,
                     'items': {'type': 'array', 'minItems': 1, 'maxItems': 6,
                               'items': {'type': 'string', 'maxLength': 512}}},
        },
        'required': ['turn', 'kind', 'rows']
    }
}


def strip_hint(text):
    return SUFFIX.sub('', text)


def visual(args):
    if not isinstance(args, dict) or set(args) != {'turn', 'kind', 'rows'}:
        return None
    rows, kind = args['rows'], args['kind']
    if kind not in ('table', 'bars', 'steps') or not isinstance(rows, list) or not 1 <= len(rows) <= 20:
        return None
    for row in rows:
        if not isinstance(row, list) or not 1 <= len(row) <= 6 or len(row) != len(rows[0]):
            return None
        if any(not isinstance(cell, str) or not cell.strip() or len(cell) > 512
               or not cell.isprintable() for cell in row):
            return None
    if kind == 'steps':
        if len(rows[0]) != 1:
            return None
    elif len(rows) < 2:
        return None
    if kind == 'bars' and (len(rows[0]) != 2 or any(
            not re.fullmatch(r'[0-9]{1,15}(?:\.[0-9]{1,12})?', r[1]) for r in rows[1:])):
        return None
    return kind, rows


class Bridge:
    def __init__(self):
        base = os.getenv('XDG_RUNTIME_DIR')
        if not base or not os.path.isdir(base) or not os.access(base, os.W_OK | os.X_OK) or len(base) > 64:
            base = '/tmp'
        self._dir = tempfile.TemporaryDirectory(prefix='launcher-', dir=base)
        self.path = str(Path(self._dir.name) / 'display')
        self._socket = socket.socket(socket.AF_UNIX)
        self._lock = threading.Lock()
        self._token = self._active = self._bound = None
        self._result = None
        try:
            self._socket.bind(self.path)
            self._socket.listen(4)
            self._socket.settimeout(0.25)
            self._thread = threading.Thread(target=self._listen, daemon=True)
            self._thread.start()
        except (OSError, RuntimeError) as exc:
            self._socket.close()
            self._dir.cleanup()
            raise OSError('Cannot start local visual receiver') from exc

    def server(self):
        """Mint before each new, loaded or resumed ACP session."""
        with self._lock:
            self._token = secrets.token_hex(32)
            self._active = self._bound = self._result = None
            return {'name': 'launcher', 'command': sys.executable,
                    'args': ['-I', str(Path(__file__).resolve())],
                    'env': [{'name': 'LAUNCHER_ENDPOINT', 'value': self.path},
                            {'name': 'LAUNCHER_SESSION', 'value': self._token},
                            {'name': 'LAUNCHER_VERSION', 'value': VERSION}]}

    def begin(self, instance_id, session):
        with self._lock:
            self._result = self._active = None
            if not self._token or not instance_id:
                return ''
            if session:
                identity = (instance_id, session)
                if self._bound and identity != self._bound:
                    return ''
                self._bound = identity
            elif self._bound:
                return ''
            turn = secrets.token_hex(16)
            self._active = (instance_id, turn)
            return HINT.format(turn=turn)

    def bind(self, instance_id, session):
        with self._lock:
            if self._active and self._active[0] == instance_id and session and not self._bound:
                self._bound = (instance_id, session)

    def cancel(self):
        with self._lock:
            self._active = self._result = None

    def finish(self, instance_id, session):
        with self._lock:
            result = self._result if self._bound == (instance_id, session) else None
            self._active = self._result = None
            return [result] if result else []

    def close(self):
        self.cancel()
        self._socket.close()
        self._thread.join(timeout=1)
        self._dir.cleanup()

    def _accept(self, msg):
        if not isinstance(msg, dict):
            return False
        args = msg.get('args')
        data = visual(args)
        session = msg.get('session')
        turn = args.get('turn') if isinstance(args, dict) else None
        with self._lock:
            if (not data or not self._active or not self._bound or self._result
                    or self._bound[0] != self._active[0]
                    or not isinstance(session, str) or not self._token
                    or not secrets.compare_digest(session, self._token)
                    or not isinstance(turn, str)
                    or not secrets.compare_digest(turn, self._active[1])):
                return False
            self._result = data
            return True

    def _listen(self):
        while True:
            try:
                conn, _ = self._socket.accept()
            except TimeoutError:
                continue
            except OSError:
                return
            with conn:
                try:
                    deadline = time.monotonic() + 0.5
                    buf = bytearray()
                    while len(buf) <= LIMIT:
                        remaining = deadline - time.monotonic()
                        if remaining <= 0:
                            raise TimeoutError
                        conn.settimeout(remaining)
                        chunk = conn.recv(min(4096, LIMIT + 1 - len(buf)))
                        if not chunk:
                            break
                        buf.extend(chunk)
                        if b'\n' in chunk:
                            break
                    nl = buf.find(b'\n')
                    line = bytes(buf[:nl + 1]) if nl != -1 else b''
                    ok = bool(line) and len(line) <= LIMIT and self._accept(json.loads(line))
                    conn.settimeout(0.25)
                    conn.sendall(b'1' if ok else b'0')
                except (OSError, ValueError, RecursionError):
                    pass


def deliver(args):
    try:
        msg = json.dumps({'session': os.environ['LAUNCHER_SESSION'], 'args': args}).encode() + b'\n'
        if len(msg) > LIMIT:
            return False
        with socket.socket(socket.AF_UNIX) as conn:
            conn.settimeout(1)
            conn.connect(os.environ['LAUNCHER_ENDPOINT'])
            conn.sendall(msg)
            return conn.recv(1) == b'1'
    except (KeyError, OSError, ValueError, RecursionError):
        return False


def serve():
    ready = False
    while True:
        line = sys.stdin.buffer.readline(LIMIT + 1)
        if not line or len(line) > LIMIT:
            return
        try:
            msg = json.loads(line)
        except (ValueError, RecursionError):
            return
        if not isinstance(msg, dict) or msg.get('jsonrpc') != '2.0' or 'id' not in msg:
            continue
        ident = msg['id']
        if type(ident) not in (int, str):
            continue
        reply = {'jsonrpc': '2.0', 'id': ident}
        method, params = msg.get('method'), msg.get('params')
        if not isinstance(params, dict):
            params = {}
        if method == 'initialize':
            ready = True
            reply['result'] = {'protocolVersion': '2025-06-18', 'capabilities': {'tools': {}},
                               'serverInfo': {'name': 'gnopilot', 'version': VERSION}}
        elif method == 'ping':
            reply['result'] = {}
        elif ready and method == 'tools/list':
            reply['result'] = {'tools': [TOOL]}
        elif ready and method == 'tools/call' and params.get('name') == TOOL['name']:
            ok = deliver(params.get('arguments'))
            text = 'Visual queued.' if ok else 'Unavailable. Answer normally without retrying.'
            reply['result'] = {'isError': not ok, 'content': [{'type': 'text', 'text': text}]}
        else:
            reply['error'] = {'code': -32601, 'message': 'Unsupported method'}
        print(json.dumps(reply), flush=True)


if __name__ == '__main__':
    serve()
