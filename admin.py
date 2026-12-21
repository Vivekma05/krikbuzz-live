"""Promote an existing local account from a trusted server shell."""
import os
import sys
from cricket import connect

if __name__ == '__main__':
    db = connect(os.getenv('DB','cricket.db'))
    with db:
        if not db.execute("UPDATE users SET role='admin' WHERE email=?",
                          (sys.argv[1].lower(),)).rowcount:
            sys.exit('Unknown account')
