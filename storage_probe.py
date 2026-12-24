"""Compare legacy and compact demo records using disposable in-memory databases."""
from contextlib import closing
import json
import random

from cricket import advance, connect, encode_ball
from intelligence import phrases
from match_language import generate


def size(db):
    return db.execute('PRAGMA page_count').fetchone()[0] * db.execute('PRAGMA page_size').fetchone()[0]


def measure(count=50000):
    rng = random.Random(42)
    with closing(connect(':memory:')) as legacy, closing(connect(':memory:')) as compact:
        base = size(legacy)
        ball = {}
        best = None
        for i in range(count):
            ball = advance(ball, rng.choice('0 0 0 0 1 1 1 1 1 2 2 4 4 6 W Wd Nb'.split()))
            ball['ts'] = 1800000000.123456 + 2.3*i
            if ball['complete'] and (not best or ball['overRuns'] >= best['overRuns']):
                best = ball
            old_line = phrases(ball)[ball['seq'] % 2]
            new_line = generate(ball)
            for db, encode in ((legacy, json.dumps), (compact, encode_ball)):
                line = old_line if db is legacy else new_line
                db.execute('INSERT INTO balls(seq,data) VALUES(?,?)',(ball['seq'], encode(ball)))
                db.execute('UPDATE balls SET line=? WHERE seq=?',(line, ball['seq']))
                if ball['ended']:
                    leader = max(ball['scores'], key=ball['scores'].get)
                    highlights = [f"{leader} led with {ball['scores'][leader]} runs.",
                                  f"Over {best['over']} yielded {best['overRuns']} runs.",
                                  f"Final run rate: {ball['score']['runRate']:.2f}."]
                    summary = dict(innings=ball['innings'], team=ball['team'],
                                   score=ball['score'], highlights=highlights)
                    db.execute('INSERT INTO summaries VALUES(?,?)',(ball['innings'], json.dumps(summary)))
            if ball['ended']:
                best = None
        for label, db in [('legacy',legacy), ('compact',compact)]:
            db.commit()
            growth = size(db) - base
            daily = growth / count * 86400 / 2.3 / 1_000_000
            print(f'{label}: {count} balls, {growth} bytes growth, {daily:.2f} MB/day, '
                  f'{daily*39:.1f} MB/39 days')


if __name__ == '__main__':
    measure()
