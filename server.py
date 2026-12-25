import asyncio
import hashlib
import json
import logging
import os
import random
import secrets
import sqlite3
import time
from pathlib import Path

from aiohttp import web
from provider import Provider, LOG as provider_log
from cricket import BUCKETS, connect, decode_ball, latest, deliver, target
from hosting import database_path, listener
from intelligence import abusive, ask, commentary, summary

DB = web.AppKey('db')
SIGNAL = web.AppKey('signal')
SOCKETS = web.AppKey('sockets')
HASH_SLOTS = web.AppKey('hash_slots')
WORKER = web.AppKey('worker')
REDIS = web.AppKey('redis')
CLIENT = web.AppKey('client')
INTERVAL = web.AppKey('interval')
BODY = web.RequestKey('body')

ROOT = Path(__file__).parent/'public'
routes = web.RouteTableDef()
reply = web.json_response


def check(ok, status=400, message='Invalid request'):
    if not ok:
        raise Problem(status, message)


class Problem(Exception):
    pass


@web.middleware
async def errors(request, handler):
    try:
        if request.method == 'POST':
            try:
                data = json.loads(await request.text() or '{}')
            except (ValueError, UnicodeError):
                raise Problem(400,'Invalid JSON')
            check(isinstance(data,dict))
            request[BODY] = data
        return await handler(request)
    except Problem as exc:
        return reply({'error':exc.args[1]}, status=exc.args[0])


def field(r,key,size=300):
    value = r[BODY].get(key)
    check(isinstance(value,str) and value.strip() and len(value)<=size,400,'Invalid '+key)
    return value if key=='password' else value.strip()


def digest(token):
    return hashlib.sha256(token.encode()).digest()


def password_hash(password, salt):
    return hashlib.scrypt(password.encode(), salt=salt,n=16384,r=8,p=1)


def identity(r, role=None):
    header = r.headers.get('Authorization','')
    token = header[7:] if header.startswith('Bearer ') else ''
    user = r.app[DB].execute("""SELECT users.id,name,role FROM sessions
        JOIN users ON uid=users.id WHERE hash=? AND expires>?""",
        (digest(token),time.time())).fetchone()
    check(user,401,'Please sign in')
    check(not role or role==user['role'],403,'Role not permitted')
    return user


@routes.post('/api/auth/logout')
async def logout(r):
    identity(r)
    with r.app[DB] as db:
        db.execute('DELETE FROM sessions WHERE hash=?',(digest(r.headers['Authorization'][7:]),))
    return reply({'status':'ok'})


@routes.get('/api/health')
async def health(r):
    # A listening web process with a stalled simulator cannot serve the demo.
    try:
        last = latest(r.app[DB])
    except sqlite3.Error:
        raise Problem(503, 'Database unavailable')
    now = time.time()
    if r.app[INTERVAL] and now - last.get('ts', 0) > max(10, 3*r.app[INTERVAL]):
        raise Problem(503, 'Waiting for simulator')
    return reply({'status':'ok'}, headers={
        'Cache-Control': 'no-store', 'X-Krikbuzz-Time': f'{now:.6f}'
    })


@routes.post('/api/auth/{action:signup|login}')
async def auth(r):
    db = r.app[DB]
    email = field(r,'email').lower()
    password = field(r,'password')
    check('@' in email and len(password)>=8,400,'Enter an email and at least 8 password characters')
    signup = r.match_info['action']=='signup'
    row = db.execute('SELECT * FROM users WHERE email=?',(email,)).fetchone()
    salt = secrets.token_bytes(16) if signup or not row else row['salt']
    async with r.app[HASH_SLOTS]:
        hashed = await asyncio.to_thread(password_hash,password,salt)
    with db:
        if signup:
            try:
                db.execute("INSERT INTO users VALUES(NULL,?,?,?,?,'fan')",
                           (email,field(r,'name',32),salt,hashed))
            except sqlite3.IntegrityError:
                raise Problem(409,'Email already registered')
        else:
            check(row and secrets.compare_digest(row['password'],hashed),401,'Invalid credentials')
        user = dict(db.execute('SELECT id,email,name,role FROM users WHERE email=?',(email,)).fetchone())
        token = secrets.token_urlsafe(32)
        db.execute('INSERT INTO sessions VALUES(?,?,?)',(digest(token),user['id'],time.time()+604800))
    return reply(dict(token=token,user=user))


def state(db):
    b = latest(db)
    i,o = target(b)
    row = db.execute('SELECT data FROM summaries ORDER BY innings DESC LIMIT 1').fetchone()
    return dict(id='demo',lastBall=b,nextOver=dict(innings=i,over=o),
                summary=json.loads(row[0]) if row else None)


@routes.get('/api/matches')
async def matches(r):
    return reply([state(r.app[DB])])


def since(r):
    n = r.query.get('since','0')
    check(n.isdecimal() and len(n)<=18)
    return int(n)


def history(db, cursor, through=2**63-1):
    return [dict(decode_ball(b),commentary=line) for b,line in db.execute(
        'SELECT data,line FROM balls WHERE seq>? AND seq<=? ORDER BY seq LIMIT 128',
        (cursor, through))]


@routes.get('/api/matches/demo/balls')
async def balls(r):
    cursor = since(r)
    db = r.app[DB]
    # Freeze the upper sequence, but release the read cursor before every
    # network write so slow readers don't hold WAL checkpoints open.
    through = db.execute('SELECT coalesce(max(seq),0) FROM balls').fetchone()[0]
    response = web.StreamResponse(headers={'Content-Type':'application/json'})
    await response.prepare(r)
    await response.write(b'{"balls":[')
    separator = b''
    while cursor < through:
        batch = history(db, cursor, through)
        if not batch:
            raise RuntimeError('Delivery history changed during read')
        await response.write(separator + json.dumps(batch, separators=(',', ':'))[1:-1].encode())
        separator = b','
        cursor = batch[-1]['seq']
        await asyncio.sleep(0)
    await response.write(b']}')
    await response.write_eof()
    return response


def board(db):
    return [dict(row) for row in db.execute("""SELECT uid,name,sum(points) points
        FROM picks JOIN users ON users.id=uid WHERE points IS NOT NULL
        GROUP BY uid ORDER BY points DESC,uid LIMIT 100""")]


@routes.get('/api/matches/demo/leaderboard')
async def leaders(r):
    return reply(board(r.app[DB]))


@routes.post('/api/matches/demo/predictions')
async def predict(r):
    db = r.app[DB]
    uid = identity(r,'fan')['id']
    body = r[BODY]
    i,o = body.get('innings'),body.get('over')
    bucket = field(r,'bucket')
    check(type(i)==type(o)==int and bucket in BUCKETS)
    with db:
        db.execute('BEGIN IMMEDIATE')
        check((i,o)==target(latest(db)),409,'Prediction window closed')
        try:
            db.execute('INSERT INTO picks VALUES(?,?,?,?,NULL)',(uid,i,o,bucket))
        except sqlite3.IntegrityError:
            raise Problem(409,'Already predicted')
    return reply(dict(innings=i,over=o,bucket=bucket))


@routes.get('/api/matches/demo/predictions')
async def my_pick(r):
    uid = identity(r)['id']
    db = r.app[DB]
    row = db.execute('SELECT bucket FROM picks WHERE uid=? AND innings=? AND over=?',
                     (uid,*target(latest(db)))).fetchone()
    return reply(dict(bucket=row[0] if row else None))


def check_chat_quota(db, uid, now):
    count = db.execute('SELECT count(*) FROM chat WHERE uid=? AND ts>?',
                       (uid,now-10)).fetchone()[0]
    check(count<5,429,'Five messages per 10 seconds. Try again shortly.')


@routes.post('/api/matches/demo/chat')
async def chat(r):
    uid = identity(r)['id']
    text = field(r,'text')
    db = r.app[DB]
    check_chat_quota(db, uid, time.time())
    blocked = await abusive(r.app[CLIENT],text)
    check(blocked is not None,503,'Moderation unavailable. Please try again later.')
    check(not blocked,422,'Please keep chat respectful')
    with db:
        db.execute('BEGIN IMMEDIATE')
        now = time.time()
        check_chat_quota(db, uid, now)
        cid = db.execute('INSERT INTO chat VALUES(NULL,?,?,?)',(uid,text,now)).lastrowid
    return reply(dict(id=cid,text=text))


@routes.post('/api/matches/demo/ask')
async def question(r):
    snapshot = latest(r.app[DB])
    answer = await ask(r.app[CLIENT], snapshot, field(r,'question'))
    # Keep the JSON contract stable even if another innings starts during inference.
    headers = {'Cache-Control': 'no-store'}
    if snapshot:
        headers['X-Krikbuzz-Seq'] = str(snapshot['seq'])
        headers['X-Krikbuzz-Innings'] = str(snapshot['innings'])
        headers['X-Krikbuzz-Team'] = snapshot['team']
    return reply(dict(answer=answer), headers=headers)


def roll():
    return random.choice('0 0 0 0 1 1 1 1 1 2 2 4 4 6 W Wd Nb'.split())


@routes.post('/api/matches/demo/simulate')
async def simulate(r):
    identity(r,'admin')
    return reply(deliver(r.app[DB],roll()))


async def stream(ws,app,cursor):
    """One writer per connection. Drain the log before waiting for new commits."""
    db = app[DB]
    chat_id = max(0,db.execute('SELECT coalesce(max(id),0) FROM chat').fetchone()[0]-40)
    # A disconnect may have occurred after a ball but before its line.
    pending = {row[0] for row in db.execute(
        'SELECT seq FROM balls WHERE seq BETWEEN ? AND ?', (cursor-35,cursor))}
    revision = None
    while not ws.closed:
        if revision == app[SIGNAL].get('revision'):
            await asyncio.sleep(.06)
            continue
        revision = app[SIGNAL]['revision']
        while True:
            batch = history(db,cursor)
            for b in batch:
                await ws.send_json(b)
                cursor = b['seq']
                if not b['commentary']:
                    pending.add(cursor)
            if len(batch)<128:
                break
            await asyncio.sleep(0)
        for seq in tuple(pending):
            line = db.execute('SELECT line FROM balls WHERE seq=?',(seq,)).fetchone()[0]
            if line:
                await ws.send_json(dict(type='commentary',seq=seq,text=line))
                pending.remove(seq)
        rows = db.execute("""SELECT chat.id,name,text,ts FROM chat JOIN users ON users.id=uid
                             WHERE chat.id>? ORDER BY chat.id""",(chat_id,)).fetchall()
        for row in rows:
            await ws.send_json(dict(type='chat',**dict(row)))
            chat_id = row['id']
        await ws.send_str(app[SIGNAL]['snapshot'])


@routes.get('/ws')
async def socket(r):
    check(r.query.get('matchId')=='demo',404,'Unknown match')
    cursor = since(r)
    # Browsers can identify the exact cached delivery. A restored database
    # may already have reused its sequence for a different delivery.
    reset = False
    if 'sinceTs' in r.query:
        try:
            stamp = float(r.query['sinceTs'])
        except ValueError:
            raise Problem(400, 'Invalid cursor timestamp')
        check(cursor > 0 and 0 < stamp < float('inf'))
        db = r.app[DB]
        row = db.execute('SELECT data FROM balls WHERE seq=?', (cursor,)).fetchone()
        if not row or decode_ball(row[0])['ts'] != stamp:
            reset = True
            cursor = max(0, latest(db).get('seq', 0) - 36)
    ws = web.WebSocketResponse(heartbeat=20,max_msg_size=1024)
    await ws.prepare(r)
    if reset:
        await ws.send_json(dict(type='reset', since=cursor))
    r.app[SOCKETS].add(ws)
    writer = asyncio.create_task(stream(ws,r.app,cursor))
    try:
        reader = asyncio.create_task(ws.receive())
        await asyncio.wait([writer,reader],return_when=asyncio.FIRST_COMPLETED)
    finally:
        writer.cancel()
        reader.cancel()
        results = await asyncio.gather(writer,reader,return_exceptions=True)
        if isinstance(results[0],Exception):
            logging.warning('Stream ended: %s',results[0])
        r.app[SOCKETS].discard(ws)
        await ws.close()
    return ws


def refresh(app):
    db = app[DB]
    version = (db.total_changes, db.execute('PRAGMA data_version').fetchone()[0])
    if version != app[SIGNAL].get('revision'):
        app[SIGNAL].update(revision=version,snapshot=json.dumps(dict(
            type='state',leaderboard=board(db),**state(db))))


async def tick(app):
    published = app[DB].total_changes
    while True:
        try:
            if app[INTERVAL]:
                deliver(app[DB],roll(),app[INTERVAL])
            signal = app[SIGNAL]
            if app[DB].total_changes != published:
                refresh(app)
                published = app[DB].total_changes
                signal['dirty'].set()
            elif not app[REDIS] or time.monotonic() >= signal.get('poll',0):
                refresh(app)
                signal['poll'] = time.monotonic()+.4
        except sqlite3.Error:
            logging.exception('Simulator retry')
        await asyncio.sleep(.08)


async def enrich(app):
    db = app[DB]
    while True:
        try:
            row = db.execute('SELECT data FROM balls WHERE line IS NULL ORDER BY seq LIMIT 1').fetchone()
            if not row:
                await asyncio.sleep(.1)
                continue
            b = decode_ball(row[0])
            line = await commentary(app[CLIENT],b)
            report = None
            if b['ended']:
                recent = db.execute(
                    'SELECT data FROM balls WHERE seq<=? ORDER BY seq DESC',(b['seq'],))
                overs = []
                for data, in recent:
                    item = decode_ball(data)
                    if item['innings'] != b['innings']:
                        break
                    if item['complete']:
                        overs.append(item)
                recent.close()
                report = await summary(app[CLIENT],b,max(overs,key=lambda x:x['overRuns']))
            with db:
                db.execute('UPDATE balls SET line=? WHERE seq=? AND line IS NULL',(line,b['seq']))
                if report:
                    db.execute('INSERT OR IGNORE INTO summaries VALUES(?,?)',(b['innings'],json.dumps(report)))
            await asyncio.sleep(0)
        except Exception:
            logging.exception('Commentary retry')
            await asyncio.sleep(.5)


async def lifecycle(app):
    if CLIENT not in app:
        app[CLIENT] = Provider(app[DB])
    refresh(app)
    tasks = [asyncio.create_task(tick(app))]
    if app[WORKER]:
        tasks.append(asyncio.create_task(enrich(app)))
    if app[REDIS]:
        from broker import publish, subscribe
        tasks.append(asyncio.create_task(publish(app[REDIS], app[SIGNAL]['dirty'], app[DB])))
        tasks.append(asyncio.create_task(subscribe(app[REDIS], app[SIGNAL], lambda: refresh(app))))
    yield
    for task in tasks:
        task.cancel()
    await asyncio.gather(*tasks,return_exceptions=True)
    await app[CLIENT].close()
    app[DB].close()


async def shutdown(app):
    await asyncio.gather(*(ws.close(code=1001) for ws in list(app[SOCKETS])))


@routes.get('/{asset:index.html|app.js|style.css|sw.js|manifest.webmanifest|icon.svg|}')
async def static(r):
    return web.FileResponse(ROOT/(r.match_info['asset'] or 'index.html'))


def create(path='cricket.db',interval=2.3,worker=True,redis_url=None, *, local_ai=None):
    app = web.Application(middlewares=[errors],client_max_size=16384)
    if local_ai is not None:
        app[CLIENT] = local_ai
    app[DB] = connect(path)
    app[INTERVAL] = interval
    app[SIGNAL] = dict(dirty=asyncio.Event())
    app[SOCKETS] = set()
    app[WORKER] = worker
    app[REDIS] = redis_url
    app[HASH_SLOTS] = asyncio.Semaphore(4)
    app.add_routes(routes)
    app.cleanup_ctx.append(lifecycle)
    app.on_shutdown.append(shutdown)
    return app


if __name__ == '__main__':
    logging.basicConfig(level=logging.WARNING)
    provider_log.setLevel(logging.INFO)
    worker = os.getenv('WORKER','1')=='1'
    host, port = listener()
    app = create(database_path(),2.3 if worker else 0,worker,os.getenv('REDIS_URL'))
    web.run_app(app, host=host, port=port)
