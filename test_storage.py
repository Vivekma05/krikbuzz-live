import json
from pathlib import Path
import tempfile
import unittest
from contextlib import closing

from compact_history import compact
from cricket import EVENTS, advance, connect, decode_ball, deliver, encode_ball, latest


class Storage(unittest.TestCase):
    def test_roundtrip(self):
        ball = {}
        for event in list(EVENTS)*30 + ['W']*11:
            ball = advance(ball, event)
            encoded = encode_ball(ball)
            self.assertEqual(decode_ball(encoded), ball)
            self.assertEqual(list(decode_ball(encoded)['scores']), list(ball['scores']))
            self.assertLess(len(encoded), len(json.dumps(ball)) / 2)
        with self.assertRaises(ValueError):
            decode_ball('[99]')

    def test_compact_mixed_backup(self):
        with tempfile.TemporaryDirectory() as tmp:
            source, dest = Path(tmp)/'old.db', Path(tmp)/'new.db'
            with closing(connect(source)) as db, db:
                ball = {}
                for i in range(530):
                    ball = advance(ball, '1')
                    db.execute('INSERT INTO balls VALUES(?,?,?)',
                               (ball['seq'],json.dumps(ball),'Single'))
                db.execute("INSERT INTO picks VALUES(1,1,1,'6-10',10)")
                db.execute("INSERT INTO chat VALUES(1,1,'Good shot',1)")
                db.commit()
                last = deliver(db, 'Wd')
            before = source.read_bytes()
            self.assertEqual(compact(source,dest), 530)
            self.assertEqual(source.read_bytes(), before)
            self.assertLess(dest.stat().st_size, source.stat().st_size)
            with self.assertRaises(FileExistsError):
                compact(source, dest)
            with closing(connect(dest)) as db:
                self.assertEqual(latest(db), last)
                self.assertEqual(db.execute('SELECT count(line) FROM balls').fetchone()[0],530)
                self.assertEqual(db.execute('SELECT points FROM picks').fetchone()[0],10)
                self.assertEqual(db.execute('SELECT text FROM chat').fetchone()[0],'Good shot')
                self.assertEqual(deliver(db,'1')['seq'],532)
