import tempfile
import unittest
from unittest.mock import patch

from aiohttp.test_utils import TestServer

from network_test import distribution, measure, origin, receive
from server import create


class Probe(unittest.IsolatedAsyncioTestCase):
    def test_origins(self):
        for target in ('http://example.org', 'https://example.org/x',
                       'https://user@example.org', 'https://example.org?key=data'):
            with self.assertRaises(ValueError):
                origin(target)
        self.assertEqual(origin('https://example.org').scheme,'https')

    async def test_bounds(self):
        for invalid in ({'clients':51}, {'balls':0}, {'missed':11}, {'timeout':181}):
            with self.assertRaises(ValueError):
                await measure('http://127.0.0.1',**invalid)

    def test_percentiles(self):
        self.assertEqual(distribution([i/1000 for i in range(100,0,-1)]),
                         dict(p50=50,p95=95,p99=99,worst=100))

    async def test_gap_or_duplicate(self):
        class Socket:
            async def receive_json(self):
                return {'type':'ball','seq':3,'ts':0}
        for previous in (1,3):
            with self.assertRaises(ValueError):
                await receive(Socket(),previous)

    async def test_local_replay(self):
        with tempfile.TemporaryDirectory() as tmp, patch.dict('os.environ', LLM_CALL_LIMIT='0'):
            async with TestServer(create(tmp+'/probe.db',.25)) as server:
                result = await measure(str(server.make_url('/')), clients=3, balls=2, missed=1)
                self.assertEqual(result['status'],'pass')
                self.assertEqual(result['live_received'],12)
                self.assertEqual(result['reconnects'],3)
                self.assertGreaterEqual(result['replay_received'],3)
