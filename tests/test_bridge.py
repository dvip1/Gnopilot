"""Fake MCP client exercising the actual stdio-to-socket display bridge."""
import json
from pathlib import Path
import re
import stat
import subprocess
import sys
import unittest

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from gnopilot.mcp_bridge import Bridge, LIMIT, strip_hint, visual


class DisplayBridge(unittest.TestCase):
    def setUp(self):
        self.bridge = Bridge()
        self.addCleanup(self.bridge.close)
        self.server = self.bridge.server()

    def rpc(self, args, server=None, method='tools/call'):
        server = server or self.server
        env = {x['name']: x['value'] for x in server['env']}
        lines = [{'jsonrpc': '2.0', 'id': 1, 'method': 'initialize', 'params': {}},
                 {'jsonrpc': '2.0', 'method': 'notifications/initialized'},
                 {'jsonrpc': '2.0', 'id': 2, 'method': 'tools/list'},
                 {'jsonrpc': '2.0', 'id': 3, 'method': method,
                  'params': {'name': 'launcher_display', 'arguments': args}}]
        run = subprocess.run([server['command'], *server['args']], env=env,
                             input=''.join(json.dumps(line) + '\n' for line in lines), timeout=4,
                             text=True, capture_output=True, check=True)
        responses = [json.loads(line) for line in run.stdout.splitlines()]
        self.assertEqual([1, 2], [r['id'] for r in responses[:2]])
        self.assertEqual(['launcher_display'], [t['name'] for t in responses[1]['result']['tools']])
        return responses[2] if len(responses) == 3 else None

    def begin(self, chat='session'):
        hint = self.bridge.begin('driver', chat)
        self.assertEqual('user text', strip_hint('user text' + hint))
        turn = re.search(r'[a-f0-9]{32}', hint).group()
        return {'kind': 'bars', 'rows': [['Item', 'Count'], ['A', '12']], 'turn': turn}

    def test_lifecycle(self):
        self.assertEqual(stat.S_IMODE(Path(self.bridge.path).parent.stat().st_mode), 0o700)
        args = self.begin(None)
        self.assertTrue(self.rpc(args)['result']['isError'])
        self.bridge.bind('driver', 'session')
        self.assertFalse(self.rpc(args)['result']['isError'])
        self.assertTrue(self.rpc(args)['result']['isError'])
        self.assertEqual(self.bridge.finish('driver', 'session'), [('bars', args['rows'])])
        self.assertTrue(self.rpc(args)['result']['isError'])
        self.assertEqual(self.bridge.finish('driver', 'session'), [])

    def test_cancel_and_late_calls(self):
        old = self.begin()
        self.assertFalse(self.rpc(old)['result']['isError'])
        self.bridge.cancel()
        self.assertEqual(self.bridge.finish('driver', 'session'), [])
        current = self.begin()
        self.assertTrue(self.rpc(old)['result']['isError'])
        self.assertFalse(self.rpc(current)['result']['isError'])
        self.assertEqual(self.bridge.finish('other-driver', 'session'), [])
        self.assertEqual(self.bridge.begin('driver', 'other-chat'), '')

    def test_wrong_session(self):
        old = self.server
        self.server = self.bridge.server()
        args = self.begin('another')
        self.assertTrue(self.rpc(args, old)['result']['isError'])
        self.assertEqual(self.bridge.finish('driver', 'another'), [])

    def test_unavailable_and_malformed(self):
        args = self.begin()
        self.assertIn('error', self.rpc(args, method='files/open'))
        self.assertIsNone(self.rpc(dict(args, rows=[['X' * LIMIT]])))
        for rows in ([], [['Name', 'N'], ['A', 'NaN']], [['a'], ['a', 'b']], [['a'], [1]],
                     [['X' * 513]], [['test\0']], [['row']] * 21):
            self.assertIsNone(visual(dict(args, rows=rows)))
        self.assertTrue(self.rpc(dict(args, kind='html'))['result']['isError'])
        self.assertTrue(self.rpc(dict(args, file='file:///example'))['result']['isError'])
        unavailable = dict(self.server, env=[])
        self.assertTrue(self.rpc(args, unavailable)['result']['isError'])
        self.assertEqual(self.bridge.finish('driver', 'session'), [])


if __name__ == '__main__':
    unittest.main()
