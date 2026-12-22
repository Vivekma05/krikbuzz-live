"""Bounded read-only fan-out and replay probe for an authorized staging origin."""
import argparse
import asyncio
import json
import math
import time

import aiohttp
from yarl import URL


def require(condition, message):
    if not condition:
        raise ValueError(message)


def origin(value):
    url = URL(value)
    require(url.host and url.user is None and url.password is None and
            url.path == '/' and not url.query and not url.fragment, 'Use a bare origin without credentials')
    require(url.scheme == 'https' or (url.scheme == 'http' and url.host in ('127.0.0.1', '::1')),
            'HTTPS required outside numeric loopback')
    return url


async def no_redirect(*args):
    raise ValueError('Unexpected redirect. Use the final staging origin directly.')


async def get(client, path):
    async with client.get(path, allow_redirects=False) as response:
        require(response.status == 200, f'{path} returned HTTP {response.status}')
        return await response.json()


def clock_bounds(samples, resolution):
    # A fast loopback request can start and end on the same clock tick.
    # Include one client tick and the server header's six-decimal rounding.
    margin = resolution + 0.000001
    lo = max(start - server for start, server, end in samples) - margin
    hi = min(end - server for start, server, end in samples) + margin
    require(lo <= hi, 'Clock probes disagree or response is cached')
    return lo, hi


async def clock_interval(client):
    # The server generated its timestamp somewhere between request and receipt.
    # Bound client time minus server time without assuming symmetric routing.
    samples = []
    for _ in range(5):
        start = time.time()
        async with client.get('/api/health', allow_redirects=False) as response:
            require(response.status == 200 and await response.json() == {'status':'ok'}, 'Health failed')
            end = time.time()
            server = float(response.headers['X-Krikbuzz-Time'])
            require(math.isfinite(server) and end >= start, 'Invalid clock sample')
            samples.append((start, server, end))
    return clock_bounds(samples, time.get_clock_info('time').resolution)


def distribution(samples):
    ordered = sorted(samples)
    return {name: round(1000*ordered[math.ceil(len(ordered)*p)-1], 3)
            for name, p in [('p50', .50), ('p95', .95), ('p99', .99), ('worst', 1)]}


async def head(client):
    matches = await get(client, '/api/matches')
    return next(m['lastBall']['seq'] for m in matches if m['id']=='demo')


async def receive(ws, previous):
    while True:
        msg = await asyncio.wait_for(ws.receive_json(), 7)
        if msg['type']=='state':
            return None
        if msg['type']=='ball':
            received = time.time()
            require(type(msg['seq']) is int and msg['seq']==previous+1,
                    f"Expected seq {previous+1}, received {msg['seq']}")
            return msg['seq'], msg['ts'], received


async def together(count, func):
    async with asyncio.TaskGroup() as group:
        tasks = [group.create_task(func(i)) for i in range(count)]
    return [t.result() for t in tasks]


async def window(client, endpoint, count, balls, cursor, through):
    """Drain the known replay gap, then time an identical future range on every socket."""
    sockets = []
    deliveries = [[] for _ in range(count)]
    replay_times = []

    async def join(i):
        started = time.monotonic()
        ws = await client.ws_connect(endpoint, max_msg_size=256*1024)
        sockets.append(ws)
        last = cursor
        while True:
            item = await receive(ws, last)
            if item is None:
                require(last >= through, f'Incomplete replay through {through}, got {last}')
                return ws, last
            deliveries[i].append(item)
            last = item[0]
            if last == through:
                replay_times.append(time.monotonic()-started)

    try:
        connected = await together(count, join)
        # Avoid counting deliveries produced during the TLS/WS handshakes as live.
        start = await head(client)
        require(start >= max(seq for _, seq in connected), 'Head moved backwards')
        end = start + balls

        async def watch(i):
            ws, last = connected[i]
            while last < end:
                item = await receive(ws, last)
                if item is not None:
                    deliveries[i].append(item)
                    last = item[0]

        await together(count, watch)
    finally:
        await asyncio.gather(*(ws.close() for ws in sockets))

    reference = (await get(client, f'/api/matches/demo/balls?since={cursor}'))['balls']
    expected = [(b['seq'],b['ts']) for b in reference if b['seq'] <= end]
    require(len(expected) == end-cursor, 'History length mismatch')
    delays = []
    for fan in deliveries:
        require([(seq,ts) for seq,ts,_ in fan] == expected, 'Socket and persisted history differ')
        delays.extend(arrival-ts for seq,ts,arrival in fan if seq > start)
    require(len(delays)==count*balls, 'Live delivery count mismatch')
    return end, delays, replay_times, expected, [start+1, end]


async def measure(target, clients=50, balls=5, missed=2, timeout=90):
    start = time.monotonic()
    url = origin(target)
    require(1 <= clients <= 50 and 1 <= balls <= 20 and 1 <= missed <= 10 and
            5 <= timeout <= 180, 'Outside probe bounds')
    trace = aiohttp.TraceConfig()
    trace.on_request_redirect.append(no_redirect)
    async with asyncio.timeout(timeout), aiohttp.ClientSession(
            base_url=url, timeout=aiohttp.ClientTimeout(total=10), trace_configs=[trace]) as client:
        ws = url.with_scheme('wss' if url.scheme=='https' else 'ws').with_path('/ws')
        before = await clock_interval(client)
        initial = await head(client)
        cursor, first, _, history, first_range = await window(
            client, ws.with_query(matchId='demo',since=initial), clients, balls, initial, initial)
        # No clients connected here. Measure the actual gap, independent of cadence.
        while True:
            high = await head(client)
            if high >= cursor+missed:
                break
            await asyncio.sleep(.5)
        _, second, replay, more, second_range = await window(
            client, ws.with_query(matchId='demo',since=cursor), clients, balls, cursor, high)
        after = await clock_interval(client)
    require(len(replay)==clients, 'Missing replay confirmation')
    require(max(before[0],after[0]) <= min(before[1],after[1]), 'Clock changed during test')
    low, high_offset = min(before[0],after[0]), max(before[1],after[1])
    raw = first + second
    estimate = [v - (low+high_offset)/2 for v in raw]
    upper = max(raw)-low
    require(min(raw)-low >= 0, 'Impossible timestamp or clock skew')
    history.extend(more)
    gaps = [b[1]-a[1] for a,b in zip(history, history[1:])]
    status = 'pass' if upper < 1 else ('fail' if max(raw)-high_offset >= 1 else 'inconclusive')
    if max(gaps) > 3 or min(gaps) <= 0:
        status = 'fail'
    return dict(status=status, clients=clients, live_ranges=[first_range,second_range],
                live_received=len(raw), expected_live=clients*balls*2,
                live_ms=distribution(estimate), worst_upper_ms=round(upper*1000,3),
                clock_uncertainty_ms=round((high_offset-low)*500,3),
                replay_range=[cursor+1,high], replay_received=clients*(high-cursor),
                reconnects=len(replay), reconnect_to_replay_ms=distribution(replay),
                sequence_and_history='matched', max_ball_gap_s=round(max(gaps),4),
                duration_s=round(time.monotonic()-start,3))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('origin', help='Authorized HTTPS origin, or HTTP on 127.0.0.1')
    parser.add_argument('--clients', type=int, default=50, help='1–50')
    parser.add_argument('--balls', type=int, default=5, help='Live balls per window, 1–20')
    parser.add_argument('--missed', type=int, default=2, help='Minimum replay gap, 1–10')
    parser.add_argument('--timeout', type=int, default=90, help='Overall seconds, 5–180')
    args = parser.parse_args()
    start = time.monotonic()
    try:
        result = asyncio.run(measure(args.origin,args.clients,args.balls,args.missed,args.timeout))
    except Exception as exc:
        while isinstance(exc, ExceptionGroup):
            exc = exc.exceptions[0]
        result = dict(status='error', reason=type(exc).__name__,
                      detail=str(exc) if type(exc) is ValueError else 'Probe did not complete',
                      duration_s=round(time.monotonic()-start,3))
    print(json.dumps(result, indent=2))
    raise SystemExit(0 if result['status']=='pass' else 1)


if __name__ == '__main__':
    main()
