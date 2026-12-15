"""What the dashboard's data functions raise for a request they cannot serve; server.py turns them into HTTP status
codes. Anything else that goes wrong is a bug: it becomes a 500 with a traceback in the log."""
import sqlite3


class BadRequest(ValueError):
    """The request is malformed or names something that cannot be done: 400."""


class NotFound(LookupError):
    """The request names a suite, config, route or file that does not exist: 404."""


class HttpError(Exception):
    """Any other status the HTTP layer decides on (401, 403, 413 ...)."""

    def __init__(self, status, message):
        super().__init__(message)
        self.status, self.message = status, message


def is_busy(e):
    """Whether a sqlite3.OperationalError only says that another connection holds the database right now. Only that
    may become "no estimate"; a missing table or a write on a read-only connection is a bug and must surface."""
    return e.sqlite_errorcode in (sqlite3.SQLITE_BUSY, sqlite3.SQLITE_LOCKED)
