"""Offline tests. Set TEST_LOCAL_AI=1 to include the pinned Qwen model."""
import asyncio
import os
import tempfile
import unittest
from unittest.mock import Mock, patch

from aiohttp.test_utils import TestClient, TestServer

from cricket import deliver
from intelligence import phrases
from local_ai import LocalAI
from server import DB, create


class LocalTests(unittest.IsolatedAsyncioTestCase):
    async def test_invalid_and_failed_inference(self):
        model = Mock()
        model.select.side_effect = ['made up 999', RuntimeError('unavailable')]
        client = LocalAI(model)
        self.addAsyncCleanup(client.close)
        for _ in range(2):
            self.assertEqual(await client.choose('ask', '', '', ['one', 'two'], 'one'), 'one')

    async def test_timeout_does_not_create_unbounded_work(self):
        import threading
        release = threading.Event()
        model = Mock()
        model.select.side_effect = lambda *args: release.wait(5)
        client = LocalAI(model)
        self.addAsyncCleanup(client.close)
        try:
            with patch('local_ai.request_timeout', return_value=Mock(total=.05)):
                for _ in range(5):
                    self.assertIsNone(await client.choose('moderation', '', '', ['reject','allow'], None))
            self.assertEqual(len(client.pending), 3)
        finally:
            release.set()

    @unittest.skipUnless(os.getenv('TEST_LOCAL_AI') == '1', 'Optional local model')
    async def test_real_match(self):
        from local_ai import Qwen
        self.enterContext(patch.dict(os.environ, LLM_STRICT_MODERATION='1',
                                     LLM_ASK_TIMEOUT_SECONDS='10'))
        tmp = self.enterContext(tempfile.TemporaryDirectory())
        model = LocalAI(await asyncio.to_thread(Qwen))
        app = create(tmp+'/test.db', 0, local_ai=model)
        db = app[DB]
        base = '/api/matches/demo/'
        with patch('server.Provider', side_effect=AssertionError('Unexpected HTTP provider')):
            client = await self.enterAsyncContext(TestClient(TestServer(app)))
        ws = await client.ws_connect('/ws?matchId=demo&since=0')
        with self.assertLogs('krikbuzz.local', level='INFO') as logs:
            ball = deliver(db, '4')
            async with asyncio.timeout(4):
                while (frame := await ws.receive_json())['type'] != 'ball':
                    pass
                self.assertEqual(frame['seq'], 1)
                line = frame['commentary']
                while not line:
                    frame = await ws.receive_json()
                    if frame['type'] == 'commentary' and frame['seq'] == 1:
                        line = frame['text']
            self.assertIn(line, phrases(ball))
            resp = await client.post(base+'ask', json={'question':'Who is the top scorer?'})
            answer = (await resp.json())['answer']
            self.assertIn(answer, ['Arjun leads with 4 runs.', 'Current innings: Arjun leads with 4 runs.'])
            refusal = await client.post(base+'ask', json={'question':'Who wins tomorrow?'})
            self.assertIn('can’t', (await refusal.json())['answer'])
            # Isolated session fixture, no external accounts.
            with db:
                db.execute("INSERT INTO users(id,name,role) VALUES(1,'Fan','fan')")
            with patch('server.identity', return_value={'id':1,'role':'fan'}):
                for msg, status in [('Great shot!',200), ('He is a worthless human being',422)]:
                    response = await client.post(base+'chat', json={'text':msg})
                    self.assertEqual(response.status, status)
            self.assertEqual([r[0] for r in db.execute('SELECT text FROM chat')], ['Great shot!'])
        await ws.close()
        print(line, answer, *logs.output, sep='\n')
        self.assertEqual([r.args[0] for r in logs.records],
                         ['commentary','ask','moderation','moderation'])
        self.assertTrue(all('local=accepted' in r.getMessage() for r in logs.records))
