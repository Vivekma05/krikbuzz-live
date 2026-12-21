import asyncio
import os
from pathlib import Path
import socket
import sqlite3
import sys
import tempfile
import time
import tomllib
import unittest

from aiohttp import ClientSession, ClientConnectionError
from aiohttp.test_utils import TestClient, TestServer

from hosting import database_path, listener
from server import create


class Hosting(unittest.IsolatedAsyncioTestCase):
    def test_environment(self):
        self.assertEqual(listener({}), ('127.0.0.1', 3000))
        self.assertEqual(listener({'PORT':'4242'}), ('0.0.0.0', 4242))
        with self.assertRaises(ValueError):
            listener({'PORT':'0'})
        self.assertEqual(database_path({'DB':'test.db'}), 'test.db')
        env = {'RAILWAY_ENVIRONMENT_ID':'local-test'}
        with self.assertRaises(RuntimeError):
            database_path(env)
        with tempfile.TemporaryDirectory() as volume:
            env['RAILWAY_VOLUME_MOUNT_PATH'] = volume
            self.assertEqual(database_path(env), str(Path(volume).resolve() / 'cricket.db'))
            env['DB'] = volume + '/../outside.db'
            with self.assertRaises(RuntimeError):
                database_path(env)
        with self.assertRaises(RuntimeError):
            database_path(env)

    async def test_unavailable_storage(self):
        from server import DB
        app = create(':memory:', 0, False)
        async with TestClient(TestServer(app)) as client:
            app[DB].close()
            self.assertEqual((await client.get('/api/health')).status, 503)

    async def test_restart(self):
        root = Path(__file__).resolve().parent
        deploy = tomllib.loads((root/'railway.toml').read_text())['deploy']
        self.assertEqual(deploy['startCommand'], 'python server.py')
        self.assertEqual(deploy['healthcheckPath'], '/api/health')
        with tempfile.TemporaryDirectory() as volume:
            db = Path(volume)/'cricket.db'
            previous = None
            for _ in range(2):
                with socket.socket() as sock:
                    sock.bind(('127.0.0.1', 0))
                    port = sock.getsockname()[1]
                env = dict(os.environ, HOST='127.0.0.1', PORT=str(port), WORKER='1',
                           RAILWAY_VOLUME_MOUNT_PATH=volume, RAILWAY_ENVIRONMENT_ID='test',
                           REDIS_URL='', LLM_API_KEY='')
                env.pop('DB', None)
                proc = await asyncio.create_subprocess_exec(
                    sys.executable, str(root/'server.py'), cwd=volume, env=env,
                    stdout=asyncio.subprocess.DEVNULL)
                try:
                    async with ClientSession(base_url=f'http://127.0.0.1:{port}') as client:
                        async with asyncio.timeout(40):
                            while True:
                                self.assertIsNone(proc.returncode)
                                try:
                                    async with client.get(deploy['healthcheckPath']) as res:
                                        if res.status == 200:
                                            self.assertEqual(await res.json(), {'status':'ok'})
                                            self.assertLess(abs(float(res.headers['X-Krikbuzz-Time'])-time.time()), 2)
                                            break
                                except ClientConnectionError:
                                    pass
                                await asyncio.sleep(.1)
                        self.assertTrue(db.is_file())
                        async with asyncio.timeout(6):
                            while True:
                                async with client.get('/api/matches/demo/balls?since=0') as res:
                                    balls = (await res.json())['balls']
                                if balls[-1]['seq'] > (previous or 0):
                                    break
                                await asyncio.sleep(.1)
                            if previous:
                                self.assertEqual(balls[0]['ts'], first)
                            first = balls[0]['ts']
                finally:
                    running = proc.returncode is None
                    if running:
                        proc.terminate()
                    await asyncio.wait_for(proc.wait(), 10)
                self.assertTrue(running, 'Server exited before the restart test stopped it')
                # Windows Popen.terminate uses TerminateProcess(handle, 1).
                self.assertEqual(proc.returncode, 1 if sys.platform == 'win32' else 0)
                with sqlite3.connect(db) as conn:
                    self.assertEqual(conn.execute('PRAGMA journal_mode').fetchone()[0], 'wal')
                    previous = conn.execute('SELECT max(seq) FROM balls').fetchone()[0]
                conn.close()
