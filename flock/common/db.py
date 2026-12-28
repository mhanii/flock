"""What can happen to an SQLite file that is not a bug: someone else has it, there is no room, or it is damaged."""
from __future__ import annotations

from contextlib import closing
import errno
from pathlib import Path
import sqlite3

from flock.common import git

_BUSY = {sqlite3.SQLITE_BUSY, sqlite3.SQLITE_LOCKED}
_DAMAGED = {sqlite3.SQLITE_CORRUPT, sqlite3.SQLITE_NOTADB}
_FORBIDDEN = {errno.EACCES, errno.EPERM, errno.EROFS}
_NO_ROOM = {errno.ENOSPC, getattr(errno, "EDQUOT", errno.ENOSPC)}


def _code(exc: BaseException) -> int:
    return (getattr(exc, "sqlite_errorcode", None) or 0) & 0xFF  # The rest of the number only gives details.


def no_room(exc: BaseException) -> bool:
    return isinstance(exc, OSError) and exc.errno in _NO_ROOM or _code(exc) == sqlite3.SQLITE_FULL \
        or getattr(exc, "sqlite_errorcode", None) == sqlite3.SQLITE_IOERR_SHMSIZE \
        or isinstance(exc, git.GitError) and any(words in str(exc) for words in ("No space left on device", "Out of diskspace"))


def passing(exc: BaseException) -> bool:
    """Whether trying again later is enough: a busy database or a full disk, and not a mistake of ours."""
    return no_room(exc) or _code(exc) in _BUSY


def known(exc: BaseException) -> bool:
    """Whether `explain` can say it better than a traceback."""
    return isinstance(exc, sqlite3.Error) or no_room(exc) or isinstance(exc, OSError) and exc.errno in _FORBIDDEN


def rollback(db: sqlite3.Connection) -> None:
    """After some errors, such as a full disk, SQLite has already undone it, and asking again would hide what happened."""
    if db.in_transaction:
        db.execute("ROLLBACK")


def _damaged(path: Path) -> bool:
    try:
        with closing(sqlite3.connect(f"{path.resolve().as_uri()}?mode=ro", uri=True, timeout=1)) as db:
            return db.execute("PRAGMA quick_check(1)").fetchone()[0] != "ok"
    except sqlite3.Error as exc:
        return _code(exc) in _DAMAGED


def explain(exc: BaseException, jobs: Path | None, quota: Path) -> str:
    """What happened and what to do about it, for a person. `jobs` is the database of the project, if there is one."""
    if no_room(exc):
        return "No queda espacio en el disco. Libera un poco y repite: el trabajo sigue donde estaba"
    if _code(exc) in _BUSY:
        return "Otro programa está usando los datos de Flock y no los suelta. Cierra lo que los tenga abiertos y repite"
    if _code(exc) in _DAMAGED:
        if quota.is_file() and _damaged(quota):
            return (f"El archivo {quota} está dañado. Solo guarda el gasto y la cuota de cada cuenta. "
                    "Cámbiale el nombre y repite: Flock hará otro")
        return (f"El archivo {jobs or 'flock.db'} está dañado y Flock no lo toca. Guarda los trabajos del proyecto. Recupéralo de una copia, "
                "o cámbiale el nombre y Flock empezará otro vacío. Lo ya hecho sigue en las ramas flock/ de Git")
    if _code(exc) in (sqlite3.SQLITE_READONLY, sqlite3.SQLITE_CANTOPEN, sqlite3.SQLITE_PERM):
        return f"No puedo escribir los datos de Flock. Mira los permisos de {jobs.parent if jobs else quota.parent} y de {quota.parent}"
    if isinstance(exc, OSError):
        return f"No puedo escribir en {exc.filename or 'esta carpeta'}. Mira sus permisos y repite"
    return f"Fallo en los datos de Flock: {exc}"
