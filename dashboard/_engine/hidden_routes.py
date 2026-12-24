# VENDORED from dashboard_engine/ - DO NOT EDIT HERE.
# Edit the master at EmpireSystems/dashboard_engine/ and run:
#     python EmpireSystems/tools/sync_dashboard_engine.py
# Drift is enforced by:
#     python EmpireSystems/tools/sync_dashboard_engine.py --check
"""Hidden routes answer exactly like an address the dashboard does not serve (2026-12-23).

The fleet staff routes (``/api/staff/...``) are hidden: a visitor who may not use them,
signed in or signed out, must not be able to tell them from an address that does not
exist. Every bot dashboard ends its routes with a GET-only page fallback
(``@app.get("/{path:path}")``, ``spa_fallback`` in its ``app.py``), so the router's own
answer for an address it does not serve is:

- GET: the fallback runs. For an API address (``is_api_path``) it raises
  ``unknown_address``, a 404 ``{"detail":"Not Found"}``; any other address still gets the
  page or the file it names.
- any other method: the fallback's route matches the path but not the method, so the
  router answers 405 ``{"detail":"Method Not Allowed"}`` with ``Allow: GET``.

``unknown_address(request)`` builds exactly that answer for the request's method. It is
raised through the same FastAPI exception handler the router's own answers go through, so
the status, the body bytes, the content type and every header are the router's own.

A bot applies it to its hidden routes with:

- ``hidden_session(current_user)``: the session dependency for a hidden route. It is the
  bot's own ``get_current_user``, except that a sign-in refusal (any 401: no cookie, a bad
  signature, an expired session) becomes ``unknown_address`` instead of a 401 that would
  show the route exists. The route's own gate then raises ``unknown_address(request)`` for
  a session without the staff permission.
- ``hide_other_methods(router, path, ...)``: for a hidden route that is not GET-only (a
  POST). Without it the router answers every other method on that path with
  ``Allow: POST``, to anyone, which names the route. It adds, after the real route, a
  route for every method on that exact path: a visitor gets ``unknown_address``; someone
  ``may_use`` says may use the route gets the 405 the router gave before (with the real
  route's ``Allow``) for any method but GET, and for GET the API 404 every visitor gets.

Additive and opt-in: nothing here runs unless a bot calls it.
"""

from __future__ import annotations

from collections.abc import Awaitable, Callable, Iterable

from fastapi import HTTPException, Request

from dashboard.config import SESSION_COOKIE_NAME

#: The prefix every bot dashboard mounts its API routers under (``prefix="/api"``).
API_PREFIX = "api"

#: The body text of the router's own 404 and 405 (Starlette's status phrases).
NOT_FOUND_DETAIL = "Not Found"
METHOD_NOT_ALLOWED_DETAIL = "Method Not Allowed"

#: The methods the page fallback's route serves, as the router names them in ``Allow``.
FALLBACK_METHODS = "GET"


def is_api_path(path: str, prefix: str = API_PREFIX) -> bool:
    """True when ``path`` (the page fallback's ``path``, no leading slash) is an API address.

    ``api`` itself and anything under ``api/``. Case-sensitive, as the router's own
    matching is: ``API/x`` is not mounted anywhere and stays a page address.
    """
    return path == prefix or path.startswith(prefix + "/")


def unknown_address(request: Request) -> HTTPException:
    """The exception that makes the router's own answer for an address it does not serve.

    GET is a 404 ``{"detail":"Not Found"}``; every other method is a 405
    ``{"detail":"Method Not Allowed"}`` with ``Allow: GET``, because the only route that
    matches an unserved path is the GET-only page fallback. Raise it, do not return it.
    """
    if request.method == "GET":
        return HTTPException(status_code=404, detail=NOT_FOUND_DETAIL)
    return HTTPException(status_code=405, detail=METHOD_NOT_ALLOWED_DETAIL,
                         headers={"Allow": FALLBACK_METHODS})


async def optional_session(current_user: Callable[..., Awaitable[dict]],
                           request: Request) -> dict | None:
    """The bot's ``get_current_user(request, cookie)`` answer, or None on a sign-in refusal.

    Only a 401 means "not signed in"; any other error is raised as it was.
    """
    try:
        return await current_user(request, request.cookies.get(SESSION_COOKIE_NAME))
    except HTTPException as exc:
        if exc.status_code == 401:
            return None
        raise


def hidden_session(current_user: Callable[..., Awaitable[dict]]):
    """A FastAPI dependency: the signed-in session, or ``unknown_address`` when signed out.

    ``current_user`` is the bot's own ``get_current_user`` (``request`` first, the session
    cookie second, as every bot's is). It is called as a plain function so its 401 can be
    turned into the unknown-address answer; a session it accepts is returned unchanged,
    with everything it does on the way (the guild refresh, the activity log's actor).
    """
    async def dependency(request: Request) -> dict:
        session = await optional_session(current_user, request)
        if session is None:
            raise unknown_address(request)
        return session

    return dependency


def hide_other_methods(router, path: str, *, allowed: Iterable[str],
                       may_use: Callable[[Request], Awaitable[bool]]) -> None:
    """Answer every other method on a hidden non-GET route like an unserved address.

    Call it right after the real route is added to ``router`` (the routes are tried in
    order, so the real route still takes its own method first). ``allowed`` is the real
    route's methods, joined as the router joins them for ``Allow``. ``may_use(request)``
    says whether this caller may use the route (it must fail closed); they get the 405
    they got before, any other caller ``unknown_address``. GET is the API 404 for everyone,
    as on every other API address.
    """
    allow = ", ".join(allowed)

    async def answer(request: Request):
        if request.method != "GET" and await may_use(request):
            raise HTTPException(status_code=405, detail=METHOD_NOT_ALLOWED_DETAIL,
                                headers={"Allow": allow})
        raise unknown_address(request)

    router.add_route(path, answer, methods=[], include_in_schema=False)
