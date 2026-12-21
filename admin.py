"""Promote an existing local account from a trusted server shell."""
from hosting import database_path
import sys
from cricket import connect

if __name__ == '__main__':
    db = connect(database_path())
    with db:
        if not db.execute("UPDATE users SET role='admin' WHERE email=?",
                          (sys.argv[1].lower(),)).rowcount:
            sys.exit('Unknown account')
