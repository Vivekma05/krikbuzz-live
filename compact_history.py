"""Make a verified, smaller database from a stopped, consistent SQLite backup."""
import argparse
from contextlib import closing
from pathlib import Path
import sqlite3

from cricket import decode_ball, encode_ball


def compact(source, destination):
    source = Path(source).resolve(strict=True)
    destination = Path(destination)
    with closing(sqlite3.connect(source.as_uri() + '?mode=ro', uri=True)) as original:
        # Exclusive creation prevents replacing an existing DB or the input.
        destination.touch(exist_ok=False)
        with closing(sqlite3.connect(destination)) as copy:
            original.backup(copy)
            count = 0
            cursor = 0
            while True:
                rows = copy.execute('SELECT seq,data FROM balls WHERE seq>? ORDER BY seq LIMIT 512',
                                    (cursor,)).fetchall()
                if not rows:
                    break
                changes = []
                for seq, data in rows:
                    ball = decode_ball(data)
                    encoded = encode_ball(ball)
                    if ball['seq'] != seq or decode_ball(encoded) != ball:
                        raise ValueError(f'Cannot preserve delivery {seq}')
                    if encoded != data:
                        changes.append((encoded, seq))
                with copy:
                    copy.executemany('UPDATE balls SET data=? WHERE seq=?', changes)
                cursor = rows[-1][0]
                count += len(changes)
            copy.execute('VACUUM')
            if copy.execute('PRAGMA integrity_check').fetchall() != [('ok',)]:
                raise ValueError('SQLite integrity check failed')
            return count


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('source', type=Path)
    parser.add_argument('destination', type=Path)
    args = parser.parse_args()
    print(f'Converted {compact(args.source, args.destination)} deliveries in the new copy.')
