# ---------------------------------------------------------------------------
# VENDORED from runtime_engine/ - DO NOT EDIT HERE.
# Edit the master at <repo-root>/EmpireSystems/runtime_engine/ and run:
#     python tools/sync_runtime_engine.py
# Drift is enforced by:  python tools/sync_runtime_engine.py --check
# ---------------------------------------------------------------------------
"""Single source of truth for environment loading (+ tiny typed env readers).

Every process/module loads the BOT's own env files, regardless of the current
working directory or which module is imported first: ``docker/.env`` (the deploy
env) with ``docker/.env.local`` (gitignored dev values) winning over it, or the
bot root's ``.env`` when there is no ``docker/.env``. Nothing outside the bot's
own folder is ever read: a bare ``load_dotenv()`` walks UP the folders, so from
a development checkout it would load whatever ``.env`` a parent folder holds (a
different project's). A variable already set in the process environment always
wins over every file, so in production, where the image holds no env file and
compose injects the variables, nothing is loaded and nothing changes.
"""

import logging
import os
from pathlib import Path

from dotenv import load_dotenv

_loaded = False


def bot_root() -> Path:
    """The bot's root folder: this file is vendored as ``<bot>/utils/env.py``."""
    return Path(__file__).resolve().parents[1]


def project_env_files(root: Path) -> list[Path]:
    """The env files of the bot at ``root`` that exist, in load order (the first
    file to set a variable wins): ``docker/.env.local``, then ``docker/.env``, or
    ``root/.env`` when there is no ``docker/.env``. Never a file above ``root``."""
    docker = root / "docker"
    deploy = docker / ".env"
    files = [docker / ".env.local", deploy if deploy.is_file() else root / ".env"]
    return [path for path in files if path.is_file()]


def load_project_env() -> Path | None:
    """Load the bot's own env files once (see ``project_env_files``).

    ``docker/.env.local`` is loaded FIRST so local development values win over the
    deploy env (EcomRebuild convention; it is absent in production). No file ever
    overrides a variable that is already set. Returns ``docker/.env`` when it was
    loaded, otherwise None.
    """
    global _loaded
    files = project_env_files(bot_root())
    for path in files:
        load_dotenv(path, override=False)
    _loaded = True
    deploy = bot_root() / "docker" / ".env"
    return deploy if deploy in files else None


def int_env(name: str, default: int) -> int:
    """Read an integer env var, falling back to ``default`` on unset/invalid values
    (a malformed deploy env must degrade to the default, never crash a caller)."""
    raw = os.getenv(name)
    if not raw:
        return default
    try:
        return int(raw)
    except ValueError:
        logging.getLogger(__name__).warning(
            "Invalid %s=%r; using default %d.", name, raw, default
        )
        return default
