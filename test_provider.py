"""All provider traffic in this suite terminates on an in-process loopback stub."""
import asyncio
import os
import tempfile
import unittest
from unittest.mock import patch

from aiohttp import web
from aiohttp.test_utils import TestServer

from cricket import advance, connect
from intelligence import ask, commentary, summary, abusive
from match_language import generate
from provider import FREE_MODEL, FREE_URL, Provider, request_timeout


class Limits(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.requests = []
        self.answer = 'Four for Arjun!'
        self.status = 200
        self.delay = 0

        async def fake(request):
            self.requests.append(await request.json())
            answer = self.answer
            await asyncio.sleep(self.delay)
            return web.json_response({'choices':[{'message':{'content':answer}}]},
                                     status=self.status)

        api = web.Application()
        api.router.add_post('/chat/completions', fake)
        stub = await self.enterAsyncContext(TestServer(api))
        self.enterContext(patch.dict(os.environ, {
            'RAILWAY_PROJECT_ID':'', 'RAILWAY_ENVIRONMENT_ID':'', 'LLM_FREE_ONLY':'0',
            'LLM_MODEL':'stub',
            'LLM_BASE_URL':str(stub.make_url('/')), 'LLM_API_KEY':'test', 'LLM_CALL_LIMIT':'3',
            'LLM_RPM':'40', 'LLM_STRICT_MODERATION':'0', 'LLM_TASKS':'ask,commentary,summary,moderation'
        }))
        self.path = self.enterContext(tempfile.TemporaryDirectory()) + '/test.db'
        self.db = connect(self.path)
        self.addCleanup(self.db.close)
        self.client = Provider(self.db)
        self.addAsyncCleanup(self.client.close)
        self.ball = advance({}, '4')

    async def test_railway_only_allows_free_router(self):
        os.environ.update(RAILWAY_PROJECT_ID='test', LLM_FREE_ONLY='0')
        with patch.object(self.client.http, 'post') as post:
            for url, model in ((FREE_URL, 'paid'), (FREE_URL + '/other', FREE_MODEL)):
                os.environ.update(LLM_BASE_URL=url, LLM_MODEL=model)
                await commentary(self.client, self.ball)
            post.assert_not_called()
            self.assertEqual(self.db.execute('SELECT count(*) FROM provider_calls').fetchone()[0], 0)
            os.environ.update(LLM_BASE_URL=FREE_URL, LLM_MODEL=FREE_MODEL)
            post.return_value.__aenter__.return_value.status = 429
            await commentary(self.client, self.ball)
            await commentary(self.client, self.ball)
            post.assert_called_once()
            self.assertEqual(post.call_args.args[0], FREE_URL + '/chat/completions')
            self.assertEqual(post.call_args.kwargs['json']['model'], FREE_MODEL)
            self.assertFalse(post.call_args.kwargs['allow_redirects'])

    async def test_free_rolling_budgets(self):
        def reserve(task):
            return self.client.reserve(task, None, 100, 40, free_only=True)[1]

        with patch('provider.time.time', return_value=100000) as clock:
            self.assertIsNone(reserve('commentary'))
            self.assertEqual(reserve('commentary'), 'spacing')
            self.assertIsNone(reserve('summary'))
            for _ in range(18):
                self.assertIsNone(reserve('ask'))
            self.assertEqual(reserve('moderation'), 'rate')
            clock.return_value += 61
            for _ in range(2):
                self.assertIsNone(reserve('ask'))
            self.assertEqual(reserve('ask'), 'daily_limit')
            self.assertIsNone(reserve('moderation'))
            clock.return_value = 110800
            self.assertIsNone(reserve('commentary'))
            self.assertEqual(reserve('summary'), 'spacing')
            clock.return_value = 186401
            self.assertIsNone(reserve('ask'))

    async def test_ask_timeout_configuration(self):
        os.environ.pop('LLM_ASK_TIMEOUT_SECONDS', None)
        self.assertEqual(request_timeout('ask').total, 10)
        for seconds in ('2', '8.5', '12'):
            os.environ['LLM_ASK_TIMEOUT_SECONDS'] = seconds
            timeout = request_timeout('ask')
            self.assertEqual(timeout.total, float(seconds))
            self.assertGreater(timeout.ceil_threshold, timeout.total)
        for invalid in ('', 'bad', 'nan', 'inf', '-1', '0', '1.6', '12.1'):
            os.environ['LLM_ASK_TIMEOUT_SECONDS'] = invalid
            self.assertEqual(await ask(self.client, self.ball, 'top scorer'),
                             'Arjun leads with 4 runs.')
        self.assertEqual(self.requests, [])
        self.assertEqual(self.db.execute('SELECT count(*) FROM provider_calls').fetchone()[0], 0)
        for task in ('commentary', 'summary', 'moderation'):
            self.assertEqual(request_timeout(task).total, 1.6)

    async def test_ask_timeout_and_invalid_answer_consume_slots(self):
        os.environ.update(LLM_ASK_TIMEOUT_SECONDS='2', LLM_CALL_LIMIT='2')
        self.answer = 'Current innings: Arjun leads with 4 runs.'
        self.delay = 2.5
        expected = 'Arjun leads with 4 runs.'
        self.assertEqual(await ask(self.client, self.ball, 'top scorer'), expected)
        self.delay = 0
        self.answer = 'Arjun leads with 999 runs.'
        self.assertEqual(await ask(self.client, self.ball, 'top scorer'), expected)
        self.assertEqual(await ask(self.client, self.ball, 'top scorer'), expected)
        self.assertEqual(len(self.requests), 2)
        self.assertEqual([r[0] for r in self.db.execute('SELECT outcome FROM provider_calls ORDER BY id')],
                         ['timeout', 'invalid'])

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
        self.assertEqual(answers.count(generate(self.ball)), 12)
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
            self.assertEqual(await commentary(self.client, self.ball), generate(self.ball))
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
        self.assertEqual(await commentary(self.client, self.ball), generate(self.ball))
        self.assertEqual(self.requests, [])
