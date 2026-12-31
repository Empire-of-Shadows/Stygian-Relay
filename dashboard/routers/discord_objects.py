"""The dashboard's Create buttons: a role or a text channel, made where it is picked (2026-12-30).

The routes are the dashboard engine's (``dashboard/_engine/create_routes.py``). Relay's part: the
panel's gates (the write one asks Discord now), and what follows a create: this dashboard's own
lists are dropped and the change history gets one entry. Text channels only, and a role is never
made mentionable: the bot pings none.
"""

from __future__ import annotations

from dashboard._engine.create_routes import make_create_router
from dashboard.auth.dependencies import panel_reader, panel_writer
from dashboard.routers.dashboard import forget_listings
from dashboard.services import audit


async def _created(session: dict, guild_id: str, kind: str, made: dict) -> None:
    forget_listings(guild_id)
    await audit.record(session, category="settings", guild_id=guild_id,
                       action="create_role" if kind == "role" else "create_channel",
                       payload={"name": made["name"], "id": made["id"]})


router = make_create_router(guild_admin=panel_reader, guild_admin_for_write=panel_writer,
                            on_created=_created)
