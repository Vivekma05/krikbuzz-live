"""All provider traffic in this suite terminates on an in-process loopback stub."""
import asyncio
import os
import tempfile
import unittest
from unittest.mock import patch

from aiohttp import web
from aiohttp.test_utils import TestServer

from cricket import advance, connect
from intelligence import ask, commentary, summary, abusive, phrases
from provider import Provider


class Limits(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.requests = []
        self.answer = 'Four for Arjun!'
        self.status = 200

        async def fake(request):
            self.requests.append(await request.json())
            return web.json_response({'choices':[{'message':{'content':self.answer}}]},
                                     status=self.status)

        api = web.Application()
        api.router.add_post('/chat/completions', fake)
        stub = await self.enterAsyncContext(TestServer(api))
        self.enterContext(patch.dict(os.environ, {
            'LLM_BASE_URL':str(stub.make_url('/')), 'LLM_API_KEY':'test', 'LLM_CALL_LIMIT':'3',
            'LLM_RPM':'40', 'LLM_STRICT_MODERATION':'0', 'LLM_TASKS':'ask,commentary,summary,moderation'
        }))
        self.path = self.enterContext(tempfile.TemporaryDirectory()) + '/test.db'
        self.db = connect(self.path)
        self.addCleanup(self.db.close)
        self.client = Provider(self.db)
        self.addAsyncCleanup(self.client.close)
        self.ball = advance({}, '4')

    async def test_disabled_by_default_and_invalid_limits(self):
        del os.environ['LLM_CALL_LIMIT']
        await commentary(self.client, self.ball)
        for limit in ('-1', '0', 'unlimited'):
            os.environ['LLM_CALL_LIMIT'] = limit
            await commentary(self.client, self.ball)
        os.environ.update(LLM_CALL_LIMIT='10', LLM_TASKS='ask')
        await commentary(self.client, self.ball)
        await ask(self.client, self.ball, 'Who wins tomorrow?')
        self.assertEqual(self.requests, [])
        await ask(self.client, self.ball, 'score')
        self.assertEqual(len(self.requests), 1)

    async def test_concurrent_budget_and_restart(self):
        answers = await asyncio.gather(*(commentary(self.client, self.ball) for _ in range(15)))
        self.assertEqual(len(self.requests), 3)
        self.assertTrue(all(req['max_tokens']==48 for req in self.requests))
        self.assertEqual(answers.count('Four for Arjun!'), 3)
        self.assertTrue(set(answers).issubset(phrases(self.ball)))
        self.assertEqual(self.db.execute(
            "SELECT count(*) FROM provider_calls WHERE outcome='accepted'").fetchone()[0], 3)
        self.db.close()
        reopened = connect(self.path)
        self.addCleanup(reopened.close)
        restarted = Provider(reopened)
        self.addAsyncCleanup(restarted.close)
        self.assertIn('4/0', await ask(restarted, self.ball, 'score'))
        self.assertFalse(await abusive(restarted, 'Great shot!'))
        self.assertEqual(len((await summary(restarted,self.ball,self.ball))['highlights']), 3)
        self.assertEqual(len(self.requests), 3)

    async def test_rolling_window_and_failed_requests_count(self):
        os.environ['LLM_RPM'] = '1'
        self.status = 429
        for _ in range(2):
            self.assertIn(await commentary(self.client, self.ball), phrases(self.ball))
        self.assertEqual(len(self.requests), 1)
        with self.db:
            self.db.execute('UPDATE provider_calls SET ts=ts-61')
        self.status = 200
        self.answer = 'Invented score 999'
        self.assertNotIn('999', await ask(self.client,self.ball,'score'))
        self.assertEqual(len(self.requests), 2)
        self.assertEqual([r[0] for r in self.db.execute('SELECT outcome FROM provider_calls ORDER BY id')],
                         ['http_429','invalid'])

    async def test_accounting_failure_prevents_dispatch(self):
        with self.db:
            self.db.execute('DROP TABLE provider_calls')
        self.assertIn(await commentary(self.client, self.ball),phrases(self.ball))
        self.assertEqual(self.requests, [])
