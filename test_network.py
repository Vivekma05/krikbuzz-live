import tempfile
import unittest
from unittest.mock import patch

from aiohttp.test_utils import TestServer

from network_test import clock_bounds, distribution, measure, origin, receive
from server import create


class Probe(unittest.IsolatedAsyncioTestCase):
    def test_same_tick_rounded_headers(self):
        # The two headers round in opposite directions within a microsecond.
        samples = [(t, float(f'{t:.6f}'), t) for t in (100.0000004, 101.0000006)]
        for tick in (1e-9, 0.015625):
            low, high = clock_bounds(samples, tick)
            self.assertLessEqual(low, -tick)
            self.assertGreaterEqual(high, tick)
            self.assertLessEqual(high - low, 2 * (tick + 1e-6))

    def test_clock_disagreement_still_rejected(self):
        with self.assertRaisesRegex(ValueError, 'Clock probes disagree'):
            clock_bounds([(100, 100, 100.001), (101, 100.9, 101.001)], 0.015625)

    def test_clock_bounds_preserve_offset_and_asymmetric_latency(self):
        low, high = clock_bounds([(101, 100, 101.1), (102.02, 101, 102.2)], 0.001)
        self.assertAlmostEqual(low, 1.02 - 0.001001)
        self.assertAlmostEqual(high, 1.1 + 0.001001)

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
