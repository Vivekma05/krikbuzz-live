"""Optional Redis wakeups. SQLite is authoritative even during a broker outage."""
import asyncio
import logging

from redis.asyncio import Redis
from redis.exceptions import RedisError

CHANNEL = 'krikbuzz:demo:changes'


async def publish(url, dirty, db):
    async with Redis.from_url(url, socket_timeout=.5) as client:
        while True:
            await dirty.wait()
            dirty.clear()
            seq = db.execute('SELECT coalesce(max(seq),0) FROM balls').fetchone()[0]
            try:
                await client.publish(CHANNEL,seq)
            except RedisError as exc:
                logging.warning('Publish failed (%s), using database polling',type(exc).__name__)
                await asyncio.sleep(1)


async def subscribe(url, signal, refresh):
    async with Redis.from_url(url) as client:
        while True:
            try:
                async with client.pubsub() as sub:
                    await sub.subscribe(CHANNEL)
                    async for msg in sub.listen():
                        if msg['type']=='message':
                            signal['received'] = int(msg['data'])
                            refresh()
                        elif msg['type']=='subscribe':
                            signal['subscribed'] = True
            except RedisError as exc:
                logging.warning('Subscription retry (%s)',type(exc).__name__)
                await asyncio.sleep(1)
