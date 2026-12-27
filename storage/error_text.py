# ---------------------------------------------------------------------------
# VENDORED from storage_engine/ - DO NOT EDIT HERE.
# Edit the master at <repo-root>/EmpireSystems/storage_engine/ and run:
#     python tools/sync_storage_engine.py
# Drift is enforced by:  python tools/sync_storage_engine.py --check
# ---------------------------------------------------------------------------
"""How an engine module writes a caught exception into a log line.

A driver error's text can repeat the command that failed, its filter included, and a
duplicate key error names the value: either way a member's id, or a whole document, reaches
the log. So a line that reports a failed read or write says what KIND of failure it was
(``describe_error``) and never what the exception says, and a traceback, which ends with the
same text, is written only for an error the driver had no part in (``traceback_for``).

No engine import here, so every engine module can use it without an import cycle.
"""

from __future__ import annotations

import re
from collections.abc import Mapping
from typing import Optional, Union

from bson.errors import BSONError
from pymongo.errors import PyMongoError

__all__ = ["describe_error", "traceback_for"]

_CODE_NAME = re.compile(r"[A-Za-z0-9_]{1,64}")


def describe_error(exc: Optional[BaseException]) -> str:
    """The exception for a log line: its type, plus the server's error ``code`` and
    ``codeName`` when it has them, and nothing else.

    ``"OperationFailure code=13 codeName=Unauthorized"``, ``"ServerSelectionTimeoutError"``.
    """
    parts = [type(exc).__name__]
    code = getattr(exc, "code", None)
    if isinstance(code, int) and not isinstance(code, bool):
        parts.append(f"code={code}")
    details = getattr(exc, "details", None)
    code_name = details.get("codeName") if isinstance(details, Mapping) else None
    if isinstance(code_name, str) and _CODE_NAME.fullmatch(code_name):
        parts.append(f"codeName={code_name}")
    return " ".join(parts)


def traceback_for(exc: BaseException) -> Union[BaseException, bool]:
    """The ``exc_info=`` value for a line about ``exc``: the exception, or ``False`` when it,
    or anything a traceback would print with it (what it was raised from, or while handling),
    is a driver or BSON error."""
    seen: set = set()
    pending = [exc]
    while pending:
        current = pending.pop()
        if current is None or id(current) in seen:
            continue
        seen.add(id(current))
        if isinstance(current, (PyMongoError, BSONError)):
            return False
        pending += [current.__cause__, current.__context__,
                    *(getattr(current, "exceptions", None) or ())]
    return exc
