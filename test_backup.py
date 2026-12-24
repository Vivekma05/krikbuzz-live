"""Restore rehearsals use synthetic fans and disposable local SQLite files."""
import asyncio
from contextlib import closing
import json
import os
from pathlib import Path
import secrets
import shutil
import tempfile
import unittest
from unittest.mock import patch

from aiohttp.test_utils import TestClient, TestServer

from backup_match import backup
from cricket import connect, deliver
from server import create, DB


class BackupTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.source = self.root / 'live.db'
        self.folder = self.root / 'snapshot'
        self.enterContext(patch.dict(os.environ, LLM_API_KEY='', LLM_CALL_LIMIT='0',
                                     LLM_STRICT_MODERATION='0'))

    def test_gap_prevents_verification_and_retry_never_overwrites(self):
        with closing(connect(self.source)) as db:
            deliver(db, '4')
            deliver(db, '1')
            with db:
                db.execute('DELETE FROM balls WHERE seq=1')
            with self.assertRaisesRegex(ValueError, 'gap'):
                backup(self.source, self.folder)
            self.assertFalse((self.folder / 'verified.json').exists())
            with self.assertRaises(FileExistsError):
                backup(self.source, self.folder)

    async def test_restore_wal_and_resume(self):
        base = '/api/matches/demo/'
        credentials = dict(email='fan@example.invalid', password=secrets.token_urlsafe(16))
        app = create(self.source, 0, worker=False)
        async with TestClient(TestServer(app)) as live:
            signup = await live.post('/api/auth/signup', json=dict(credentials, name='Fan'))
            session = await signup.json()
            headers = {'Authorization': 'Bearer ' + session['token']}
            pick = dict(innings=1, over=1, bucket='6-10')
            for path, body in [('predictions', pick), ('chat', {'text':'Great shot!'})]:
                response = await live.post(base+path, json=body, headers=headers)
                self.assertEqual(response.status, 200)
            db = app[DB]
            db.execute('PRAGMA wal_autocheckpoint=0')
            for _ in range(6):
                deliver(db, '1')
            with db:
                db.execute("UPDATE balls SET line='A single.' WHERE seq=1")
                db.execute("INSERT INTO provider_calls(ts, task) VALUES(1, 'ask')")
            self.assertGreater(Path(str(self.source)+'-wal').stat().st_size, 0)
            report = await asyncio.to_thread(backup, self.source, self.folder)
            self.assertEqual(report, json.loads((self.folder/'verified.json').read_text()))
            self.assertEqual(report['last_seq'], 6)
            self.assertEqual(report['pending_commentary'], 5)
            self.assertEqual(report['provider_calls'], 1)
            deliver(db, '4')  # Later writes must not change the saved snapshot.

        restored = self.root / 'restore.db'
        shutil.copyfile(self.folder/'cricket.db', restored)
        app = create(restored, 0)
        async with TestClient(TestServer(app)) as client:
            auth = await client.post('/api/auth/login', json=credentials)
            self.assertEqual((await auth.json())['user'], session['user'])
            self.assertEqual((await client.get(base+'predictions', headers=headers)).status, 200)
            board = await (await client.get(base+'leaderboard')).json()
            self.assertEqual(board[0]['points'], 10)
            async with asyncio.timeout(5):
                while True:
                    balls = (await (await client.get(base+'balls?since=0')).json())['balls']
                    if all(b['commentary'] for b in balls):
                        break
                    await asyncio.sleep(.05)
                self.assertEqual(len(balls), 6)
                self.assertEqual(balls[0]['commentary'], 'A single.')
                ws = await client.ws_connect('/ws?matchId=demo&since=4')
                self.assertEqual([(await ws.receive_json())['seq'] for _ in range(2)], [5, 6])
                # Reconnect also repairs commentary for balls through the cursor.
                recovered = {}
                while (chat := await ws.receive_json())['type'] == 'commentary':
                    recovered[chat['seq']] = chat['text']
                self.assertEqual(recovered, {b['seq']: b['commentary'] for b in balls[:4]})
                self.assertEqual((chat['type'], chat['text']), ('chat', 'Great shot!'))
                deliver(app[DB], '2')
                while (frame := await ws.receive_json())['type'] != 'ball':
                    pass
                self.assertEqual((frame['seq'], frame['event']), (7, '2'))
                await ws.close()
