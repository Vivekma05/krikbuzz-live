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

from aiohttp import web, ClientSession
from cricket import BUCKETS, connect, latest, deliver, target
from intelligence import abusive, ask, commentary, summary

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
            request['body'] = data
        return await handler(request)
    except Problem as exc:
        return reply({'error':exc.args[1]}, status=exc.args[0])


def field(r,key,size=300):
    value = r['body'].get(key)
    check(isinstance(value,str) and value.strip() and len(value)<=size,400,'Invalid '+key)
    return value if key=='password' else value.strip()


def digest(token):
    return hashlib.sha256(token.encode()).digest()


def password_hash(password, salt):
    return hashlib.scrypt(password.encode(), salt=salt,n=16384,r=8,p=1)


def identity(r, role=None):
    header = r.headers.get('Authorization','')
    token = header[7:] if header.startswith('Bearer ') else ''
    user = r.app['db'].execute("""SELECT users.id,name,role FROM sessions
        JOIN users ON uid=users.id WHERE hash=? AND expires>?""",
        (digest(token),time.time())).fetchone()
    check(user,401,'Please sign in')
    check(not role or role==user['role'],403,'Role not permitted')
    return user


@routes.get('/api/health')
async def health(r):
    return reply({'status':'ok'})


@routes.post('/api/auth/{action:signup|login}')
async def auth(r):
    db = r.app['db']
    email = field(r,'email').lower()
    password = field(r,'password')
    check('@' in email and len(password)>=8,400,'Enter an email and at least 8 password characters')
    signup = r.match_info['action']=='signup'
    row = db.execute('SELECT * FROM users WHERE email=?',(email,)).fetchone()
    salt = secrets.token_bytes(16) if signup or not row else row['salt']
    async with r.app['hash_slots']:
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
    return reply([state(r.app['db'])])


def since(r):
    n = r.query.get('since','0')
    check(n.isdecimal() and len(n)<=18)
    return int(n)


def history(db, cursor, batch=False):
    sql = 'SELECT data,line FROM balls WHERE seq>? ORDER BY seq'
    return [dict(json.loads(b),commentary=line)
            for b,line in db.execute(sql+(' LIMIT 128' if batch else ''),(cursor,))]


@routes.get('/api/matches/demo/balls')
async def balls(r):
    result = await asyncio.to_thread(read_history,r.app['path'],since(r))
    return web.Response(body=result,content_type='application/json')


def read_history(path,cursor):
    db = sqlite3.connect(path)
    try:
        return json.dumps(dict(balls=history(db,cursor))).encode()
    finally:
        db.close()


def board(db):
    return [dict(row) for row in db.execute("""SELECT uid,name,sum(points) points
        FROM picks JOIN users ON users.id=uid WHERE points IS NOT NULL
        GROUP BY uid ORDER BY points DESC,uid LIMIT 100""")]


@routes.get('/api/matches/demo/leaderboard')
async def leaders(r):
    return reply(board(r.app['db']))


@routes.post('/api/matches/demo/predictions')
async def predict(r):
    db = r.app['db']
    uid = identity(r,'fan')['id']
    body = r['body']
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
    db = r.app['db']
    row = db.execute('SELECT bucket FROM picks WHERE uid=? AND innings=? AND over=?',
                     (uid,*target(latest(db)))).fetchone()
    return reply(dict(bucket=row[0] if row else None))


@routes.post('/api/matches/demo/chat')
async def chat(r):
    uid = identity(r)['id']
    text = field(r,'text')
    check(not await abusive(r.app['client'],text),422,'Please keep chat respectful')
    db = r.app['db']
    with db:
        db.execute('BEGIN IMMEDIATE')
        now = time.time()
        count = db.execute('SELECT count(*) FROM chat WHERE uid=? AND ts>?',
                           (uid,now-10)).fetchone()[0]
        check(count<5,429,'Five messages per 10 seconds. Try again shortly.')
        cid = db.execute('INSERT INTO chat VALUES(NULL,?,?,?)',(uid,text,now)).lastrowid
    return reply(dict(id=cid,text=text))


@routes.post('/api/matches/demo/ask')
async def question(r):
    return reply(dict(answer=await ask(r.app['client'], latest(r.app['db']),field(r,'question'))))


def roll():
    return random.choice('0 0 0 0 1 1 1 1 1 2 2 4 4 6 W Wd Nb'.split())


@routes.post('/api/matches/demo/simulate')
async def simulate(r):
    identity(r,'admin')
    return reply(deliver(r.app['db'],roll()))
