"""Environment defaults shared by the web process and the trusted admin command."""
import os
from pathlib import Path


def database_path(env=os.environ):
    mount = env.get('RAILWAY_VOLUME_MOUNT_PATH')
    if not mount:
        if env.get('RAILWAY_ENVIRONMENT_ID') or env.get('RAILWAY_PROJECT_ID'):
            raise RuntimeError('Attach a persistent volume before starting on Railway')
        return env.get('DB', 'cricket.db')

    root = Path(mount)
    if not root.is_absolute() or not root.is_dir() or root.resolve() == Path('/'):
        raise RuntimeError('Expected an existing absolute volume directory')
    db = Path(env.get('DB', root / 'cricket.db')).resolve()
    if not db.is_relative_to(root.resolve()) or not db.parent.is_dir() or db.is_dir():
        raise RuntimeError('DB must be a file on the mounted volume')
    return str(db)


def listener(env=os.environ):
    host = env.get('HOST') or ('0.0.0.0' if env.get('PORT') else '127.0.0.1')
    port = int(env.get('PORT', '3000'))
    if not 1 <= port <= 65535:
        raise ValueError('PORT must be between 1 and 65535')
    return host, port
