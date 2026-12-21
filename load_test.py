"""Launch two isolated processes, measure delivery and reconnect all fans across ports."""
import asyncio
import os
import socket
import sys
import tempfile
import time

import aiohttp


def port():
    with socket.socket() as sock:
        sock.bind(('127.0.0.1',0))
        return str(sock.getsockname()[1])


async def run(tmp, client, processes):
    urls = []
    for worker in ('1','0'):
        p = port()
        env = dict(os.environ, HOST='127.0.0.1', DB=tmp+'/load.db', WORKER=worker, PORT=p,
                   REDIS_URL=os.getenv('TEST_REDIS_URL',''), LLM_API_KEY='')
        proc = await asyncio.create_subprocess_exec(sys.executable,'server.py',env=env,
                                                    stdout=asyncio.subprocess.DEVNULL)
        processes.append(proc)
        urls.append('http://127.0.0.1:'+p)
        async with asyncio.timeout(30):
            while proc.returncode is None:
                try:
                    async with client.get(urls[-1]+'/api/health') as res:
                        if res.status==200:
                            break
                except aiohttp.ClientError:
                    await asyncio.sleep(.1)
            else:
                raise RuntimeError('Server startup failed')

    async def next_ball(ws):
        async with asyncio.timeout(4):
            while True:
                msg = await ws.receive_json()
                if msg['type']=='ball':
                    return msg

    async def fan(index):
        url, other = urls[::1 if index%2 else -1]
        path = '/ws?matchId=demo&since='
        async with client.ws_connect(url+path+'0') as ws:
            # Discard initial history, then measure five live balls.
            while (msg := await ws.receive_json())['type']!='state':
                pass
            seq = msg['lastBall']['seq']
            delays = []
            for _ in range(5):
                b = await next_ball(ws)
                assert b['seq']==seq+1, (seq,b['seq'])
                seq += 1
                delays.append(time.time()-b['ts'])
        await asyncio.sleep(5.2)
        async with client.ws_connect(other+path+str(seq)) as ws:
            for offset in [1,2,3]:
                b = await next_ball(ws)
                assert b['seq']==seq+offset
                if offset==3:
                    assert time.time()-b['ts'] < 1
        return delays

    samples = sorted(x for group in await asyncio.gather(*(fan(i) for i in range(50))) for x in group)
    print(f'{len(samples)} live receipts, p95 {samples[237]:.3f}s, max {max(samples):.3f}s')
    print('50 cross-port reconnects, each received two missed balls then one live ball')
    assert max(samples)<1


async def main():
    processes = []
    with tempfile.TemporaryDirectory() as tmp:
        async with aiohttp.ClientSession() as client:
            try:
                await run(tmp,client,processes)
            finally:
                for p in processes:
                    if p.returncode is None:
                        p.terminate()
                await asyncio.gather(*(p.wait() for p in processes))


if __name__=='__main__':
    asyncio.run(main())
