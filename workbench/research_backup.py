"""Trusted operator backup of the local transactional reference store, not DR certification."""
from pathlib import Path
from contextlib import closing
import os,sqlite3
from .core import Invalid
from .tri_store import ResearchStore

def backup(store,destination):
    p=Path(destination)
    # Exclusive destination file: no accidental overwrite of active or historical state.
    fd=os.open(p,os.O_WRONLY|os.O_CREAT|os.O_EXCL,0o600);os.close(fd)
    try:
        with closing(sqlite3.connect(store.path,timeout=10)) as src,closing(sqlite3.connect(p,timeout=10)) as dst:
            src.backup(dst,pages=100);check=dst.execute('PRAGMA integrity_check').fetchall()
            if check!=[('ok',)]:raise Invalid('Backup integrity check failed')
        restored=ResearchStore(p,store.grant,store.members)
        with restored.tx() as db:
            rev,s=restored._read(db)
            if s['active'] and not s['invalidated']:restored._active(db,s)
        return dict(status='verified_local_backup',revision=rev,release_available=bool(s['active'] and not s['invalidated']))
    except BaseException:
        p.unlink(missing_ok=True);raise
