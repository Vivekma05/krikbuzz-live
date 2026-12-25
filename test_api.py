import asyncio
import json
import os
import tempfile
import time
import unittest
from unittest.mock import patch

from aiohttp.test_utils import TestClient, TestServer
from aiohttp import web
from server import create, DB, CLIENT
from cricket import deliver
from intelligence import commentary, ask
from match_language import generate

BASE = '/api/matches/demo/'


class Contract(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.env = patch.dict(os.environ, LLM_API_KEY='', LLM_CALL_LIMIT='0', LLM_RPM='40',
                              LLM_STRICT_MODERATION='0', LLM_TASKS='ask,commentary,summary,moderation')
        self.env.start()
        self.tmp = tempfile.TemporaryDirectory()
        self.path = self.tmp.name+'/test.db'
        self.app = create(self.path,0)
        self.db = self.app[DB]
        self.client = TestClient(TestServer(self.app))
        await self.client.start_server()
        self.headers = {}

    async def asyncTearDown(self):
        await self.client.close()
        self.tmp.cleanup()
        self.env.stop()

    async def post(self,path,status=200,**body):
        res = await self.client.post(path if path.startswith('/') else BASE+path,
                                     json=body,headers=self.headers)
        data = await res.json()
        self.assertEqual(res.status,status,data)
        return data

    async def get(self,path):
        res = await self.client.get(path)
        self.assertEqual(res.status,200)
        return await res.json()

    async def login(self):
        values = dict(email='test@example.org',password='a good password')
        signup = await self.post('/api/auth/signup',**values,name='Test',role='admin')
        self.assertEqual(signup['user']['role'],'fan')
        self.assertTrue(signup['token'])
        login = await self.post('/api/auth/login',**values)
        self.assertEqual(login['user'],signup['user'])
        self.headers = {'Authorization':'Bearer '+login['token']}

    async def receive(self,ws,kind):
        async with asyncio.timeout(5):
            while True:
                msg = await ws.receive_json()
                if msg['type']==kind:
                    return msg

    async def test_contract(self):
        self.assertEqual(await self.get('/api/health'),{'status':'ok'})
        self.assertEqual((await self.get('/api/matches'))[0]['id'],'demo')
        await self.post('simulate',401)
        await self.login()
        await self.post('simulate',403)
        pick = dict(innings=1,over=1,bucket='6-10')
        await self.post('predictions',**pick)
        await self.post('predictions',409,**pick)
        deliver(self.db,'Wd')
        with self.db:
            self.db.execute('DELETE FROM picks')
        await self.post('predictions',409,**pick)
        await self.post('predictions',innings=1,over=2,bucket='6-10')
        for e in '000000111111':
            deliver(self.db,e)
        self.assertEqual((await self.get(BASE+'leaderboard'))[0]['points'],10)
        self.assertEqual([b['seq'] for b in (await self.get(BASE+'balls?since=10'))['balls']],[11,12,13])
        self.assertIn('Arjun',(await self.post('ask',question='Who is the top scorer?'))['answer'])
        self.assertIn('can’t',(await self.post('ask',question='Predict 999 runs'))['answer'])
        with self.db:
            self.db.execute("UPDATE users SET role='admin'")
        await self.post('simulate')
        await self.post('predictions',403,**pick)

    async def test_chat(self):
        await self.login()
        ws = await self.client.ws_connect('/ws?matchId=demo&since=0')
        await self.post('chat',422,text='you are an idiot')
        await self.post('chat',422,text='I will hurt you and your family')
        for _ in range(5):
            await self.post('chat',text='Great shot!')
        await self.post('chat',429,text='Great shot!')
        self.assertEqual((await self.receive(ws,'chat'))['text'],'Great shot!')
        await ws.close()

    async def test_chat_safety_and_cricket_language(self):
        await self.login()
        for text in ("I'll punch your face", 'They should break his legs',
                     'I hope your family dies', 'you are an id\u200biot', 'you_moron'):
            await self.post('chat',422,text=text)
        self.assertEqual(self.db.execute('SELECT count(*) FROM chat').fetchone()[0], 0)
        for text in ('What a delivery!', 'Break the partnership', 'I will attack your bowling',
                     'Poor batting today', 'What a catch!'):
            await self.post('chat',text=text)
        await self.post('chat',429,text='Great shot!')

    async def test_provider(self):
        async def fake(r):
            self.assertIn('messages',await r.json())
            return web.json_response({'choices':[{'message':{'content':'999 fake runs'}}]})
        api = web.Application()
        api.router.add_post('/chat/completions',fake)
        async with TestServer(api) as stub:
            with patch.dict(os.environ,LLM_API_KEY='test',LLM_CALL_LIMIT='10',LLM_BASE_URL=str(stub.make_url('')).rstrip('/')):
                b = deliver(self.db,'4')
                self.assertNotIn('999',await commentary(self.app[CLIENT],b))
                self.assertNotIn('999',await ask(self.app[CLIENT],b,'score'))

    async def test_fifty(self):
        loop = asyncio.get_running_loop()
        loop.set_debug(False)
        async with TestClient(TestServer(create(self.path,2.3))) as peer:
            async def join(i,since=0):
                return await (peer if i%2 else self.client).ws_connect(f'/ws?matchId=demo&since={since}')
            fans = await asyncio.gather(*(join(i) for i in range(50)))
            async def watch(ws):
                delays = []
                for seq in range(1,6):
                    b = await self.receive(ws,'ball')
                    self.assertEqual(b['seq'],seq)
                    delays.append(time.time()-b['ts'])
                return delays
            results = await asyncio.gather(*(watch(ws) for ws in fans))
            worst = max(map(max,results))
            print(f'250 receipts, worst {worst:.3f}s')
            self.assertLess(worst,1)
            await asyncio.gather(*(ws.close() for ws in fans))
            for _ in range(3):
                deliver(self.db,'1')
            ws = await join(0,5)
            for seq in range(6,10):
                self.assertEqual((await self.receive(ws,'ball'))['seq'],seq)
            await ws.close()

    async def test_summary(self):
        for _ in range(30):
            deliver(self.db,'1')
        async with asyncio.timeout(3):
            while not (report := (await self.get('/api/matches'))[0]['summary']):
                await asyncio.sleep(.05)
        self.assertEqual(len(report['highlights']),3)
        stored = (await self.get(BASE+'balls'))['balls']
        self.assertEqual(len(stored), 30)
        for ball in stored:
            self.assertEqual(ball['commentary'], generate(ball))
        self.assertEqual(self.db.execute('SELECT count(*) FROM provider_calls').fetchone()[0], 0)
        self.assertEqual(deliver(self.db,'0')['innings'],2)

    async def test_replay_across_batches_and_restart(self):
        snapshots = []
        for _ in range(275):
            snapshots.append(deliver(self.db,'1'))
        with self.db:
            self.db.executemany('UPDATE balls SET data=? WHERE seq=?',
                                [(json.dumps(b), b['seq']) for b in snapshots[:130]])
        async with TestClient(TestServer(create(self.path,0))) as restarted:
            snapshot = (await self.get(BASE+'balls?since=0'))['balls']
            for item in snapshot:
                item.pop('commentary')
            self.assertEqual(snapshot, snapshots)
            self.assertEqual(await self.get(BASE+'balls?since=275'), {'balls':[]})
            ws = await restarted.ws_connect('/ws?matchId=demo&since=7')
            for expected in range(8,277):
                if expected==90:
                    deliver(self.db,'2')
                self.assertEqual((await self.receive(ws,'ball'))['seq'],expected)
            await ws.close()

    async def test_timestamped_reconnect_after_restore(self):
        origin = '/ws?matchId=demo&since='
        for invalid in ('0&sinceTs=1', '1&sinceTs=nan', '1&sinceTs=inf', '1&sinceTs=bad'):
            self.assertEqual((await self.client.get(origin+invalid)).status, 400)
        async with self.client.ws_connect(origin+'80&sinceTs=1') as ws:
            self.assertEqual(await ws.receive_json(), {'type':'reset', 'since':0})
            self.assertEqual((await ws.receive_json())['type'], 'state')
        balls = [deliver(self.db, '1') for _ in range(140)]
        for cursor in (100, 170):
            async with self.client.ws_connect(origin+str(cursor)+'&sinceTs=1') as ws:
                self.assertEqual(await ws.receive_json(), {'type':'reset', 'since':104})
                for seq in range(105,141):
                    self.assertEqual((await ws.receive_json())['seq'], seq)
        async with self.client.ws_connect(origin+'1&sinceTs='+str(balls[0]['ts'])) as ws:
            for seq in range(2,141):
                frame = await ws.receive_json()
                self.assertEqual((frame['type'], frame['seq']), ('ball', seq))

    async def test_slow_provider_does_not_block(self):
        started, release = asyncio.Event(), asyncio.Event()

        async def slow(r):
            started.set()
            await release.wait()
            return web.json_response({'choices':[{'message':{'content':'Four for Arjun!'}}]})

        api = web.Application()
        api.router.add_post('/chat/completions',slow)
        async with TestServer(api) as stub:
            with patch.dict(os.environ,LLM_API_KEY='test',LLM_CALL_LIMIT='10',LLM_BASE_URL=str(stub.make_url('')).rstrip('/')):
                ws = await self.client.ws_connect('/ws?matchId=demo&since=0')
                try:
                    deliver(self.db,'4')
                    await asyncio.wait_for(started.wait(),2)
                    deliver(self.db,'1')
                    async with asyncio.timeout(1):
                        for n in (1,2):
                            self.assertEqual((await self.receive(ws,'ball'))['seq'],n)
                finally:
                    release.set()
                msg = await self.receive(ws,'commentary')
                self.assertEqual(msg['text'],'Four for Arjun!')
                await ws.close()

    async def test_slow_ask_keeps_snapshot_while_balls_stream(self):
        started = asyncio.Event()
        answer = 'Current innings: Arjun leads with 4 runs.'

        async def slow(request):
            await request.json()
            started.set()
            await asyncio.sleep(2)
            return web.json_response({'choices':[{'message':{'content':answer}}]})

        api = web.Application()
        api.router.add_post('/chat/completions', slow)
        async with TestServer(api) as stub:
            os.environ.update(LLM_API_KEY='test', LLM_CALL_LIMIT='1', LLM_TASKS='ask',
                              LLM_BASE_URL=str(stub.make_url('/')))
            os.environ.pop('LLM_ASK_TIMEOUT_SECONDS', None)
            deliver(self.db, '4')
            ws = await self.client.ws_connect('/ws?matchId=demo&since=1')
            async with asyncio.TaskGroup() as tasks:
                question = tasks.create_task(self.client.post(
                    BASE+'ask', json={'question':'Who is the top scorer?'}))
                await asyncio.wait_for(started.wait(), 2)
                async with asyncio.timeout(1):
                    for seq in (2, 3):
                        deliver(self.db, '6')
                        self.assertEqual((await self.receive(ws, 'ball'))['seq'], seq)
                self.assertFalse(question.done())
            await ws.close()
            response = question.result()
            self.assertEqual(response.status, 200)
            self.assertEqual(await response.json(), {'answer':answer})
            self.assertEqual(response.headers['X-Krikbuzz-Seq'], '1')
            self.assertEqual(response.headers['X-Krikbuzz-Innings'], '1')
            self.assertEqual(response.headers['X-Krikbuzz-Team'], 'India')
            self.assertEqual(await self.post('ask', question='Who is the top scorer?'),
                             {'answer':'Arjun leads with 16 runs.'})
            self.assertEqual([r[0] for r in self.db.execute('SELECT outcome FROM provider_calls')],
                             ['accepted'])

    async def test_ask_before_first_ball(self):
        response = await self.client.post(BASE+'ask', json={'question':'score'})
        self.assertEqual(response.status, 200)
        self.assertIn('can’t', (await response.json())['answer'])
        self.assertNotIn('X-Krikbuzz-Seq', response.headers)

    async def test_race_and_live_board(self):
        await self.login()
        ws = await self.client.ws_connect('/ws?matchId=demo&since=0')
        async def pick():
            response = await self.client.post(BASE+'predictions',headers=self.headers,
                json=dict(innings=1,over=1,bucket='0-5'))
            await response.read()
            return response.status
        statuses = await asyncio.gather(*(pick() for _ in range(8)))
        self.assertEqual(sorted(statuses), [200]+[409]*7)
        for _ in range(6):
            deliver(self.db,'1')
        async with asyncio.timeout(3):
            while not (leaders := (await self.receive(ws,'state'))['leaderboard']):
                pass
        self.assertEqual(leaders[0]['points'],3)
        await ws.close()

    async def test_logout_and_bad_credentials(self):
        await self.login()
        await self.post('/api/auth/login',401,email='test@example.org',password='wrongpassword')
        await self.post('/api/auth/logout')
        await self.post('chat',401,text='hello')

    async def test_model_moderation(self):
        async def reject(r):
            return web.json_response({'choices':[{'message':{'content':'reject'}}]})
        api = web.Application()
        api.router.add_post('/chat/completions',reject)
        await self.login()
        async with TestServer(api) as stub:
            with patch.dict(os.environ,LLM_API_KEY='test',LLM_CALL_LIMIT='10',LLM_BASE_URL=str(stub.make_url('')).rstrip('/')):
                await self.post('chat',422,text='Great shot!')
        self.assertEqual(self.db.execute('SELECT count(*) FROM chat').fetchone()[0],0)

    async def test_cycle_boundary(self):
        await self.login()
        await self.post('predictions',innings=1,over=1,bucket='0-5')
        for event in '0'*30 + 'W' + '1'*24:
            deliver(self.db,event)
        pick = dict(innings=3,over=1,bucket='6-10')
        state = (await self.get('/api/matches'))[0]
        self.assertEqual(state['nextOver'],dict(innings=3,over=1))
        await self.post('predictions',**pick)
        await self.post('predictions',409,**pick)
        for _ in range(5):
            final = deliver(self.db,'1')
        self.assertTrue(final['ended'])
        self.assertEqual((final['team'],final['total'],final['wickets']),('Australia',29,1))
        start = deliver(self.db,'Wd')
        self.assertEqual((start['innings'],start['team'],start['over']),(3,'India',1))
        self.assertEqual(start['score'],dict(runs=1,wickets=0,legalBalls=0,overs='0.0',runRate=0))
        self.assertEqual(start['scores'],{'Arjun':0})
        locked = await self.post('predictions',409,**pick)
        self.assertIn('closed',locked['error'])
        ws = await self.client.ws_connect('/ws?matchId=demo&since=59')
        for seq in (60,61):
            self.assertEqual((await self.receive(ws,'ball'))['seq'],seq)
        for _ in range(6):
            ball = deliver(self.db,'1')
        self.assertEqual(ball['score'],dict(runs=7,wickets=0,legalBalls=6,overs='1.0',runRate=7))
        for seq in range(62,68):
            self.assertEqual((await self.receive(ws,'ball'))['seq'],seq)
        self.assertEqual((await self.get(BASE+'leaderboard'))[0]['points'],20)
        await ws.close()

    async def test_strict_moderation_fails_closed(self):
        await self.login()
        with patch.dict(os.environ, LLM_STRICT_MODERATION='1'):
            await self.post('chat',503,text='Great shot!')
            await self.post('chat',422,text='you are an idiot')
        self.assertEqual(self.db.execute('SELECT count(*) FROM chat').fetchone()[0],0)
