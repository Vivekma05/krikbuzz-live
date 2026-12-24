"""Copy a Krikbuzz database to a new private directory and check its replay log."""
import argparse
from contextlib import closing
import json
import math
from pathlib import Path
import sqlite3
import time

from cricket import decode_ball


def verify(db):
    if db.execute('PRAGMA integrity_check').fetchall() != [('ok',)]:
        raise ValueError('SQLite integrity check failed')
    tables = ('users', 'sessions', 'picks', 'chat', 'summaries', 'provider_calls')
    counts = {name: db.execute(f'SELECT count(*) FROM {name}').fetchone()[0]
              for name in tables}
    last = pending = 0
    for seq, data, missing in db.execute(
            'SELECT seq,data,line IS NULL FROM balls ORDER BY seq'):
        try:
            ball = decode_ball(data)
            valid = (seq == last + 1 and ball['seq'] == seq and ball['type'] == 'ball'
                     and ball['matchId'] == 'demo' and math.isfinite(ball['ts']))
        except (ValueError, KeyError, TypeError, OverflowError):
            valid = False
        if not valid:
            raise ValueError(f'Invalid delivery or gap at sequence {seq}')
        last = seq
        pending += missing
    return dict(counts, last_seq=last, pending_commentary=pending)


def backup(source, directory):
    source = Path(source).resolve(strict=True)
    directory = Path(directory)
    destination = directory / 'cricket.db'
    with closing(sqlite3.connect(source.as_uri() + '?mode=ro', uri=True)) as live:
        # A fresh directory also prevents stale WAL files attaching to the copy.
        directory.mkdir(mode=0o700, exist_ok=False)
        deadline = time.monotonic() + 120

        def deadline_check(status, remaining, total):
            if status != sqlite3.SQLITE_DONE and time.monotonic() > deadline:
                raise TimeoutError('Snapshot timed out. Retry during a quieter window.')

        with closing(sqlite3.connect(destination)) as copy:
            live.backup(copy, pages=512, progress=deadline_check)
            # Make the snapshot self-contained. The app re-enables WAL on startup.
            if copy.execute('PRAGMA journal_mode=DELETE').fetchone()[0] != 'delete':
                raise RuntimeError('Could not consolidate snapshot')
            report = verify(copy)
    report['bytes'] = destination.stat().st_size
    with (directory / 'verified.json').open('x', encoding='utf-8') as out:
        json.dump(report, out, indent=2)
    return report


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('source', type=Path)
    parser.add_argument('directory', type=Path, help='New directory outside the repository')
    args = parser.parse_args()
    print(json.dumps(backup(args.source, args.directory), indent=2))
