"""Stygian-Relay dashboard configuration.

Loaded at import time - missing required vars raise RuntimeError immediately
so the process fails fast rather than blowing up mid-request.
"""

import os
from pathlib import Path

from dotenv import load_dotenv

from utils.env import load_project_env

_env_dir = Path(__file__).parent.parent / "docker"
if (_env_dir / ".env").exists():
    load_dotenv(_env_dir / ".env")
else:
    # The bot's own fallback files only (a bare load_dotenv() walks up into parent folders).
    load_project_env()
# Dev override: docker/.env.local (gitignored) wins when present.
load_dotenv(_env_dir / ".env.local", override=True)

# ── Discord OAuth (shared GateKeeper credentials for cross-subdomain SSO) ──

GATEKEEPER_CLIENT_ID = os.getenv("GATEKEEPER_CLIENT_ID", "")
GATEKEEPER_CLIENT_SECRET = os.getenv("GATEKEEPER_CLIENT_SECRET", "")

# Aliases the oauth.py router uses (same names as TheHost for portability).
DASHBOARD_CLIENT_ID = GATEKEEPER_CLIENT_ID
DASHBOARD_CLIENT_SECRET = GATEKEEPER_CLIENT_SECRET

BOT_TOKEN = os.getenv("DISCORD_TOKEN", "") or os.getenv("BOT_TOKEN", "")
DISCORD_API_BASE = "https://discord.com/api/v10"

REDIRECT_URI = os.getenv("GATEKEEPER_REDIRECT_URI") or os.getenv(
    "REDIRECT_URI", "https://relay.eosofficial.club/auth/discord/callback"
)

# ── Database ────────────────────────────────────────────────────────────────

MONGO_URI = os.getenv("MONGO_URI", "")
SHARED_SESSIONS_URI = os.getenv("SHARED_SESSIONS_URI", "")

# ── Session ─────────────────────────────────────────────────────────────────

# Must match the key used by TheHost / TheCodex / EcomBackend for SSO to work.
SECRET_KEY = os.getenv("DASHBOARD_SECRET_KEY", "") or os.getenv("SECRET_KEY", "")
SESSION_COOKIE_NAME = "eos_session"
SESSION_MAX_AGE_DAYS = 30

# Production: set to ".eosofficial.club" so one cookie covers every subdomain.
COOKIE_DOMAIN: str | None = os.getenv("COOKIE_DOMAIN") or None

# ── Server ──────────────────────────────────────────────────────────────────

# Production mode drives the Secure flag on the shared session cookie. Accept either
# convention (ENVIRONMENT=production OR IS_PRODUCTION=1/true/yes) so codex and relay
# behave identically regardless of which spelling a deployment sets.
IS_PRODUCTION = (
    os.getenv("ENVIRONMENT", "").lower() == "production"
    or os.getenv("IS_PRODUCTION", "").lower() in ("1", "true", "yes")
)
HOST = os.getenv("DASHBOARD_HOST") or os.getenv("HOST", "0.0.0.0")
PORT = int(os.getenv("DASHBOARD_PORT") or os.getenv("PORT", "54013"))

# CORS. Dev origins (Vite/localhost) are gated out of production: with
# allow_credentials=True a stray localhost page must never be a valid origin.
_DEV_CORS_ORIGINS: list[str] = [
    "http://localhost:5173",
]
CORS_ORIGINS: list[str] = ([] if IS_PRODUCTION else _DEV_CORS_ORIGINS) + [
    "https://relay.eosofficial.club",
]

# ── Discord permission flags ─────────────────────────────────────────────────

MANAGE_GUILD_PERMISSION = 0x20
ADMINISTRATOR_PERMISSION = 0x8

# ── Shared dashboard-engine seam values (read by dashboard/_engine/) ──────────
# OAuth redirect allowlist (regex, anchored ^...$) + fallback, used by _engine/auth/oauth.py.
# Relay admits loopback (127.0.0.1) for local dev in addition to localhost.
OAUTH_REDIRECT_ALLOWLIST = (
    r"^https?://(localhost(:\d+)?|127\.0\.0\.1(:\d+)?|([a-z0-9-]+\.)?eosofficial\.club)(/.*)?$"
)
OAUTH_DEFAULT_REDIRECT = "/me"

# Rate-limit route table for _engine/rate_limit.py: (path-prefix, bucket, max, window_s).
# First match wins. The per-guild stats route is limited via rate_limit_dependency instead.
RATE_LIMITS: list[tuple[str, str, int, int]] = [
    ("/auth/discord/callback", "oauth_callback", 10, 60),
    ("/auth/discord", "oauth_start", 20, 60),
    ("/api/me", "me", 100, 60),
]

# Reverse proxies whose X-Forwarded-For header may be trusted for client-IP
# resolution (_engine/rate_limit.py). Comma-separated peer IPs; when the
# immediate peer is not listed, the socket address is used instead so a client
# cannot spoof a fresh rate-limit bucket per request. Set this in docker/.env
# when the dashboard runs behind a reverse proxy, or all proxied clients share
# one bucket.
import os as _os
TRUSTED_PROXY_IPS = frozenset(
    ip.strip()
    for ip in _os.getenv("TRUSTED_PROXY_IPS", "").split(",")
    if ip.strip()
)



# ── Validation ───────────────────────────────────────────────────────────────

def _validate_config() -> None:
    missing: list[str] = []
    if not GATEKEEPER_CLIENT_ID:
        missing.append("GATEKEEPER_CLIENT_ID")
    if not GATEKEEPER_CLIENT_SECRET:
        missing.append("GATEKEEPER_CLIENT_SECRET")
    if not MONGO_URI:
        missing.append("MONGO_URI")
    if not SHARED_SESSIONS_URI:
        missing.append("SHARED_SESSIONS_URI")
    if not SECRET_KEY:
        missing.append("DASHBOARD_SECRET_KEY")
    if missing:
        raise RuntimeError(
            f"Relay dashboard: missing required env vars: {', '.join(missing)}"
        )


_validate_config()
