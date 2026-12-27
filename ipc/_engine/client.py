# ---------------------------------------------------------------------------
# VENDORED from runtime_engine/ - DO NOT EDIT HERE.
# Edit the master at <repo-root>/EmpireSystems/runtime_engine/ and run:
#     python tools/sync_runtime_engine.py
# Drift is enforced by:  python tools/sync_runtime_engine.py --check
# ---------------------------------------------------------------------------
"""The outbound side: every call this bot makes to a sibling service.

There is one client, it is a singleton, and it owns one ``aiohttp`` session for
the process. Nothing else in a bot should be constructing sessions or URLs to
reach another service - if a second place starts doing that, the "all the
cross-service code is in one directory" property is gone and it does not come
back.

Retry policy, which is the only interesting decision in this file:

  * A VERDICT is never retried. "Your bag is full" does not become "yes" on a
    second ask, and retrying a refusal just wastes the provider's time.
  * A NON-VERDICT is retried once, and ONLY when the call carries an
    idempotency key. Without that key a retry could do the work twice, which is
    strictly worse than reporting an unknown outcome.
  * AN UNCLEAR TRY STAYS UNCLEAR. When one try may have done the work (a timeout,
    a connection lost after sending) and the other proves only that IT never ran
    (the peer restarting), the caller gets the unclear result. Only a verdict on
    the retry replaces it.

So the caller's contract is simple: pass a stable idempotency key for anything
that changes state, and treat ``answered=False`` as "we do not know" rather
than as "no".
"""

from __future__ import annotations

import asyncio
import json
from typing import Any, Dict, Optional

import aiohttp

from storage.log import get_logger

from . import config
from .protocol import (
    HEADER_IDEMPOTENCY,
    HEADER_KEY,
    HEADER_SERVICE,
    ROUTE_PREFIX,
    IpcResult,
    Reason,
    is_engine_code,
    unanswered,
)

logger = get_logger("IPC")

# Statuses where the provider definitively did NOT do the work. Treating these
# as answers lets a caller compensate with confidence instead of guessing.
_DEFINITIVE_REFUSALS = {400, 401, 404}

_RETRY_BACKOFF_SECONDS = 0.25

# Unanswered codes that still prove the work never ran.
_NEVER_RAN_CODES = {Reason.UNREACHABLE, Reason.NOT_READY}


def _aiohttp_errors(*names: str) -> tuple[type, ...]:
    """The named aiohttp exception classes this aiohttp version has.

    Several bots do not pin aiohttp, and older versions lack some of these. A
    missing class matches nothing, instead of raising AttributeError while an
    error is being handled.
    """
    return tuple(cls for cls in (getattr(aiohttp, name, None) for name in names) if cls)


_BEFORE_SENDING = _aiohttp_errors("ClientConnectorError", "InvalidURL", "NonHttpUrlClientError")
_IN_A_REDIRECT = _aiohttp_errors("RedirectClientError")


def _never_ran(result: IpcResult) -> bool:
    """True when this try proves the capability was not run by it.

    Nothing was sent, or the provider's ENGINE refused the request before any
    capability saw it (HTTP 400, 401, 404, or 503 not ready).
    """
    if result.answered:
        return not result.ok and is_engine_code(result.code)
    return result.code in _NEVER_RAN_CODES


def _nothing_was_sent(exc: aiohttp.ClientError) -> bool:
    """True only for errors raised before any byte of the request left this bot.

    No connection was made (refused, DNS, TLS), or the peer's URL is unusable.
    Every other client error (the server disconnected, a reset, a broken
    payload) can come after the request was sent. A bad URL in a REDIRECT is
    such a case too: something had already received the request.
    """
    return isinstance(exc, _BEFORE_SENDING) and not isinstance(exc, _IN_A_REDIRECT)


async def _read_text(response: aiohttp.ClientResponse) -> str:
    """The body as text, whatever its bytes are.

    A body that is not valid text for its declared charset, or a charset that is
    not a text one, must not hide the status that came with it. A connection lost
    while reading still raises its ``aiohttp.ClientError``.
    """
    try:
        return await response.text()
    except (UnicodeError, LookupError):
        return (await response.read()).decode("utf-8", errors="replace")


class IpcClient:
    """Calls capabilities on other services."""

    def __init__(self):
        self._session: Optional[aiohttp.ClientSession] = None

    async def _get_session(self) -> aiohttp.ClientSession:
        if self._session is None or self._session.closed:
            self._session = aiohttp.ClientSession()
        return self._session

    async def close(self) -> None:
        if self._session is not None and not self._session.closed:
            await self._session.close()
        self._session = None

    async def call(
        self,
        service: str,
        capability: str,
        params: Optional[Dict[str, Any]] = None,
        *,
        idempotency_key: Optional[str] = None,
        timeout: Optional[float] = None,
    ) -> IpcResult:
        """Call ``capability`` on ``service``. Never raises.

        Every failure - unknown peer, unreachable host, timeout, bad response -
        comes back as an ``IpcResult``, because a caller that has already taken
        a member's currency cannot be handed an exception mid-transaction.
        """
        base = config.peer_url(service)
        if not base:
            logger.error(f"IPC call to unknown service {service!r} - not in the PEERS map")
            return unanswered(
                Reason.UNKNOWN_SERVICE,
                "That service is not configured on this bot.",
            )

        url = f"{base}{ROUTE_PREFIX}/call/{capability}"
        headers = {
            HEADER_SERVICE: config.service_name(),
            HEADER_KEY: config.shared_secret(),
            "Content-Type": "application/json",
        }
        if idempotency_key:
            headers[HEADER_IDEMPOTENCY] = str(idempotency_key)

        try:
            body = {"params": dict(params or {})}
            json.dumps(body)
        except (TypeError, ValueError, RecursionError) as exc:
            # Checked here, where it is certain that nothing was sent.
            logger.error(
                f"IPC {service}/{capability} not sent: its params are not valid JSON "
                f"({type(exc).__name__})"
            )
            return unanswered(Reason.UNREACHABLE, "That request could not be sent.")
        client_timeout = aiohttp.ClientTimeout(total=timeout or config.default_timeout())
        attempts = 2 if idempotency_key else 1

        last: IpcResult = unanswered(Reason.UNREACHABLE, "That service did not respond.")
        unclear: Optional[IpcResult] = None
        for attempt in range(attempts):
            if attempt:
                await asyncio.sleep(_RETRY_BACKOFF_SECONDS)
                logger.info(f"IPC retrying {service}/{capability} (key={idempotency_key!r})")
            last = await self._attempt(url, headers, body, client_timeout, service, capability)
            if _never_ran(last):
                if last.answered:
                    break  # refused by the provider's engine: a retry changes nothing
            elif last.answered:
                return last
            else:
                unclear = last
        # A try that never ran says nothing about an earlier one that may have.
        return unclear if unclear is not None else last

    async def _attempt(
        self,
        url: str,
        headers: Dict[str, str],
        body: Dict[str, Any],
        client_timeout: aiohttp.ClientTimeout,
        service: str,
        capability: str,
    ) -> IpcResult:
        try:
            session = await self._get_session()
            # No peer redirects. Following one would hand the shared secret to another
            # address, and a failure there would read as if this peer never got the call.
            async with session.post(
                url, json=body, headers=headers, timeout=client_timeout,
                allow_redirects=False,
            ) as response:
                if response.status == 200:
                    try:
                        payload = await response.json()
                    except Exception:
                        logger.error(f"IPC {service}/{capability} returned unreadable JSON")
                        return unanswered(
                            Reason.BAD_RESPONSE,
                            "That service sent a response we could not read.",
                        )
                    return IpcResult.from_payload(payload)

                text = (await _read_text(response))[:500]
                definitive = response.status in _DEFINITIVE_REFUSALS
                code, reason = _decode_error(text, response.status)
                logger.error(
                    f"IPC {service}/{capability} -> HTTP {response.status} "
                    f"({code}): {reason}"
                )
                return IpcResult(
                    ok=False, code=code, reason=reason, answered=definitive
                )
        except asyncio.TimeoutError:
            logger.error(f"IPC {service}/{capability} timed out")
            return unanswered(Reason.TIMEOUT, "That service did not respond in time.")
        except aiohttp.ClientError as exc:
            logger.error(f"IPC {service}/{capability} transport failure: {exc}")
            if _nothing_was_sent(exc):
                return unanswered(Reason.UNREACHABLE, "That service could not be reached.")
            return unanswered(
                Reason.UNCLEAR, "The connection to that service was lost before it answered."
            )
        except Exception as exc:
            # Last resort, for an error no branch above knows, so that ``call`` keeps
            # its promise not to raise. It also catches a bug in this method, which is
            # why the type is logged with the traceback. The request may have been sent.
            logger.exception(
                f"IPC {service}/{capability} failed unexpectedly ({type(exc).__name__})"
            )
            return unanswered(
                Reason.UNCLEAR, "Something went wrong while waiting for that service."
            )

    async def capabilities(
        self, service: str, *, timeout: Optional[float] = None
    ) -> Optional[Dict[str, Any]]:
        """Fetch a peer's capability catalogue, or None if it cannot be read.

        Used by admin UIs that let someone pick a capability from a list rather
        than typing another service's internal keys by hand.
        """
        base = config.peer_url(service)
        if not base:
            return None
        headers = {
            HEADER_SERVICE: config.service_name(),
            HEADER_KEY: config.shared_secret(),
        }
        client_timeout = aiohttp.ClientTimeout(total=timeout or config.default_timeout())
        try:
            session = await self._get_session()
            async with session.get(
                f"{base}{ROUTE_PREFIX}/capabilities", headers=headers, timeout=client_timeout,
                allow_redirects=False,  # the headers carry the shared secret
            ) as response:
                if response.status != 200:
                    logger.warning(
                        f"IPC catalogue for {service!r} -> HTTP {response.status}"
                    )
                    return None
                catalogue = await response.json()
                if not isinstance(catalogue, dict):
                    logger.warning(f"IPC catalogue for {service!r} is not a JSON object")
                    return None
                return catalogue
        except (
            asyncio.TimeoutError, aiohttp.ClientError,
            ValueError, LookupError, RuntimeError,  # not JSON, or nested too deep to read
        ) as exc:
            logger.warning(
                f"IPC catalogue for {service!r} unavailable ({type(exc).__name__}): {exc}"
            )
            return None


def _decode_error(text: str, status: int) -> tuple[str, str]:
    """Pull ``code``/``reason`` out of an error body, with sane fallbacks."""
    try:
        payload = json.loads(text)
        if isinstance(payload, dict):
            return (
                str(payload.get("code") or f"http_{status}"),
                str(payload.get("reason") or f"HTTP {status}"),
            )
    except Exception:
        pass
    return f"http_{status}", f"HTTP {status}"


_client: Optional[IpcClient] = None


def get_client() -> IpcClient:
    """The process-wide client."""
    global _client
    if _client is None:
        _client = IpcClient()
    return _client


async def close_client() -> None:
    """Close the shared session. Call from the entrypoint's shutdown handler."""
    global _client
    if _client is not None:
        await _client.close()
        _client = None


__all__ = ["IpcClient", "close_client", "get_client"]
