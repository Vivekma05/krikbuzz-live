import json
import sqlite3
import time

BUCKETS = ['0-5', '6-10', '11+']
TEAMS = [
    ('India', 'Arjun Dev Rohan Ishan Raj Adi Kabir Aman Vijay Yash Om'.split()),
    ('Australia', 'Ben Jack Sam Max Tom Harry Josh Alex Will Luke Dan'.split())
]
EVENTS = {'0':0, '1':1, '2':2, '3':3, '4':4, '6':6, 'W':0, 'Wd':1, 'Nb':1}


def connect(path):
    db = sqlite3.connect(path)
    db.row_factory = sqlite3.Row
    db.executescript("""
    PRAGMA journal_mode=WAL;
    CREATE TABLE IF NOT EXISTS users(id INTEGER PRIMARY KEY,email TEXT UNIQUE,
        name TEXT,salt BLOB,password BLOB,role TEXT);
    CREATE TABLE IF NOT EXISTS sessions(hash BLOB PRIMARY KEY,uid INTEGER,expires REAL);
    CREATE TABLE IF NOT EXISTS balls(seq INTEGER PRIMARY KEY, data TEXT, line TEXT);
    CREATE INDEX IF NOT EXISTS pending ON balls(seq) WHERE line IS NULL;
    CREATE TABLE IF NOT EXISTS picks(uid INTEGER,innings INTEGER,over INTEGER,
        bucket TEXT,points INTEGER,PRIMARY KEY(uid,innings,over));
    CREATE INDEX IF NOT EXISTS target ON picks(innings,over);
    CREATE TABLE IF NOT EXISTS chat(id INTEGER PRIMARY KEY,uid INTEGER,text TEXT,ts REAL);
    CREATE INDEX IF NOT EXISTS recent ON chat(uid,ts);
    CREATE TABLE IF NOT EXISTS provider_calls(
        id INTEGER PRIMARY KEY AUTOINCREMENT, ts REAL NOT NULL, task TEXT NOT NULL,
        seq INTEGER, outcome TEXT NOT NULL DEFAULT 'reserved');
    CREATE INDEX IF NOT EXISTS provider_time ON provider_calls(ts);
    CREATE TABLE IF NOT EXISTS summaries(innings INTEGER PRIMARY KEY,data TEXT);
    """)
    return db


# Frozen on-disk layout for demo deliveries. Keep the original values, including
# strike order, batter insertion order and rounded rate, independent of future rules.
V1_FIELDS = ('seq', 'ts', 'innings', 'team', 'over', 'event', 'runs', 'legal',
             'wicket', 'batter', 'pair', 'scores', 'overRuns', 'complete', 'ended',
             'legalBalls', 'wickets', 'total')


def encode_ball(ball):
    values = [ball[field] for field in V1_FIELDS]
    return json.dumps([1, *values, ball['score']['runRate']], separators=(',', ':'))


def decode_ball(data):
    values = json.loads(data)
    if isinstance(values, dict):
        return values  # Original full JSON snapshots stay readable.
    if not isinstance(values, list) or len(values) != len(V1_FIELDS)+2 or values[0] != 1:
        raise ValueError('Unknown delivery format')
    ball = dict(zip(V1_FIELDS, values[1:-1], strict=True))
    overs, remainder = divmod(ball['legalBalls'], 6)
    ball.update(type='ball', matchId='demo', score=dict(
        runs=ball['total'], wickets=ball['wickets'], legalBalls=ball['legalBalls'],
        overs=f'{overs}.{remainder}', runRate=values[-1]))
    return ball


def latest(db):
    row = db.execute('SELECT data FROM balls ORDER BY seq DESC LIMIT 1').fetchone()
    return decode_ball(row[0]) if row else {}


def target(ball):
    if not ball or ball['ended'] or ball['over'] == 5:
        return ball.get('innings', 0)+1, 1
    return ball['innings'], ball['over']+1


def points(bucket, total):
    actual = int(total >= 6) + int(total >= 11)
    return [10, 3, 0][abs(BUCKETS.index(bucket)-actual)]


def advance(prev, event):
    new = not prev or prev['ended']
    innings = prev.get('innings', 0) + int(new)
    team, names = TEAMS[(innings-1) % 2]
    old = {} if new else prev
    legal = event not in ('Wd', 'Nb')
    n = old.get('legalBalls', 0)
    over = n//6 + 1
    runs = EVENTS[event]
    total = old.get('total', 0)+runs
    wicket = event == 'W'
    outs = old.get('wickets', 0)+wicket
    striker, other = old.get('pair', [0, 1])
    batter = names[striker]
    scores = old.get('scores', {}).copy()
    scores[batter] = scores.get(batter, 0)+(runs if legal else 0)
    if wicket:
        striker = outs+1
    elif legal and runs % 2:
        striker, other = other, striker
    n += legal
    ended = outs == 10 or n == 30
    complete = ended or (legal and n % 6 == 0)
    if complete:
        striker, other = other, striker
    subtotal = runs + (old['overRuns'] if old.get('over') == over else 0)
    return dict(type='ball', matchId='demo', seq=prev.get('seq', 0)+1,
                ts=time.time(), innings=innings, team=team, over=over,
                event=event, runs=runs, legal=legal, wicket=wicket,
                batter=batter, pair=[striker, other], scores=scores,
                overRuns=subtotal, complete=complete, ended=ended,
                score=dict(runs=total, wickets=outs, legalBalls=n,
                           overs=f'{n//6}.{n%6}', runRate=round(total*6/n, 2) if n else 0),
                legalBalls=n, wickets=outs, total=total)


def deliver(db, event, interval=0):
    with db:
        db.execute('BEGIN IMMEDIATE')
        prev = latest(db)
        if time.time()-prev.get('ts', 0) < interval:
            return
        ball = advance(prev, event)
        db.execute('INSERT INTO balls(seq,data) VALUES(?,?)',
                   (ball['seq'], encode_ball(ball)))
        if ball['complete']:
            for bucket in BUCKETS:
                db.execute('UPDATE picks SET points=? WHERE innings=? AND over=? AND bucket=?',
                           (points(bucket, ball['overRuns']), ball['innings'], ball['over'], bucket))
        return ball
