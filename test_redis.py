import asyncio
import os
import tempfile
import time
import unittest
from unittest.mock import patch

from aiohttp.test_utils import TestClient, TestServer
from cricket import deliver
from server import create, DB, SIGNAL


@unittest.skipUnless(os.getenv('TEST_REDIS_URL'),'Set TEST_REDIS_URL to an isolated Redis instance')
class RedisHub(unittest.IsolatedAsyncioTestCase):
    async def test_cross_instance(self):
        url = os.environ['TEST_REDIS_URL']
        with tempfile.TemporaryDirectory() as tmp, patch.dict(os.environ,LLM_API_KEY=''):
            source = create(tmp+'/db',0,True,url)
            edge = create(tmp+'/db',0,False,url)
            async with TestClient(TestServer(source)), TestClient(TestServer(edge)) as peer:
                async with asyncio.timeout(4):
                    while not edge[SIGNAL].get('subscribed'):
                        await asyncio.sleep(.02)
                # Disable the fallback to prove the peer wakes through Redis.
                edge[SIGNAL]['poll'] = float('inf')
                ws = await peer.ws_connect('/ws?matchId=demo&since=0')
                self.assertEqual((await ws.receive_json())['type'],'state')
                for seq in range(1,4):
                    b = deliver(source[DB],'4')
                    async with asyncio.timeout(1):
                        while (msg := await ws.receive_json())['type']!='ball':
                            pass
                    self.assertEqual(edge[SIGNAL]['received'],seq)
                    self.assertEqual(msg['seq'],seq)
                    self.assertLess(time.time()-b['ts'],1)
                await ws.close()
