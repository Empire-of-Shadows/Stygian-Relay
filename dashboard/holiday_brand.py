"""Holiday versions of the dashboard's own favicon and bot avatar.

The pages link fixed paths (``/favicon.png``, ``/brand/bot-avatar.svg`` and so on), built
into the frontend. On a holiday the backend answers those same paths with the holiday's
file from ``assets/holidays/<holiday>/``, so nothing in the frontend changes and no rebuild
is needed when a holiday starts or ends.

The calendar is the bot's own (``utils/holiday_art.current_holiday``): Halloween all of
October, Christmas December 1 to 25, New Year December 26 to January 3, by the date in its
fixed time zone. There is no per-server switch here: a favicon is one picture for the whole
site, like the bot's own profile picture.

Never at a page's cost: outside a holiday, for any other path, when the holiday file is
missing, or on any error, ``seasonal_file`` answers None and the caller serves the standard
file exactly as before.
"""

from __future__ import annotations

import os
from datetime import datetime
from typing import Dict, Optional

from storage.log import get_logger
import utils.holiday_art as holiday_art

logger = get_logger("Dashboard")

_ASSETS_DIR = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", "assets"))

# The page's path -> the picture's path under ``assets/`` (and under each holiday folder).
# The avatar is answered with the transparent SVG: it is what ``public/brand/
# bot-avatar.svg`` is a copy of.
SEASONAL_PATHS: Dict[str, str] = {
    "favicon.png": "favicons/favicon.png",
    "favicon.ico": "favicons/favicon.ico",
    "apple-touch-icon.png": "favicons/apple-touch-icon.png",
    "brand/bot-avatar.svg": "avatars/bot-avatar-transparent.svg",
}

# These pictures change with the date under an unchanged address, so a browser must ask
# again before reusing its copy (it still gets a 304 when nothing changed).
SEASONAL_CACHE_CONTROL = "no-cache"


def is_seasonal_path(path: str) -> bool:
    """Is this one of the addresses whose picture follows the holiday calendar?"""
    return path in SEASONAL_PATHS


def seasonal_file(path: str, now: Optional[datetime] = None) -> Optional[str]:
    """The holiday file to answer ``path`` with right now, or None to serve the standard one."""
    relative = SEASONAL_PATHS.get(path)
    if relative is None:
        return None
    try:
        # Looked up on the module at call time, so the test suite's pin of the calendar
        # (conftest.py) reaches this too.
        holiday = holiday_art.current_holiday(now)
        if not holiday:
            return None
        candidate = os.path.join(_ASSETS_DIR, "holidays", holiday, *relative.split("/"))
        return candidate if os.path.isfile(candidate) else None
    except Exception as e:
        logger.warning(f"Holiday picture for {path} could not be chosen ({type(e).__name__})")
        return None
