"""Live updates for the browser: a server-sent event stream of shared-resource changes (services/change_feed.py).

Each change only names a resource; the browser reloads what it shows through the normal API. A browser that
reconnects sends Last-Event-ID and gets what it missed, or `resync` (reload everything) when that is no longer
known. The stream checks the session and the account's access again every heartbeat and ends when the account
may no longer use the platform.
"""

from __future__ import annotations

import asyncio
import json

from fastapi import APIRouter, Depends, Request
from fastapi.responses import StreamingResponse
from starlette.concurrency import run_in_threadpool

from backend.app.api.dependencies import current_user, session_token
from backend.app.services.change_feed import CLOSE, Change, EventHub, Subscriber

router = APIRouter(prefix="/api", tags=["events"])

HEARTBEAT_SECONDS = 20.0


def sse(event: str, data: dict, event_id: int | None = None) -> str:
    head = f"id: {event_id}\n" if event_id is not None else ""
    return f"{head}event: {event}\ndata: {json.dumps(data, separators=(',', ':'))}\n\n"


async def event_stream(hub: EventHub, subscriber: Subscriber, backlog: list[Change] | None, still_allowed,
                       disconnected, heartbeat: float = HEARTBEAT_SECONDS):
    """What the stream sends. `still_allowed()` -> (user, access) or None re-checks the session; `disconnected()`
    tells whether the browser went away."""
    try:
        yield "retry: 3000\n\n"
        yield sse("hello", {"last_id": hub.last_id})
        sent = 0
        if backlog is None:
            yield sse("resync", {})
        else:
            for change in backlog:
                if subscriber.visible(change):
                    sent = change.id
                    yield sse("change", change.payload(), change.id)
        while True:
            try:
                item = await asyncio.wait_for(subscriber.queue.get(), timeout=heartbeat)
            except TimeoutError:
                if await disconnected():
                    return
                subject = await still_allowed()
                if subject is None:
                    yield sse("bye", {})
                    return
                subscriber.user, subscriber.access = subject
                yield ": keep-alive\n\n"
                continue
            if item is CLOSE or subscriber.closed:
                yield sse("bye", {})
                return
            if subscriber.overflowed:  # too much at once: reload everything instead
                subscriber.overflowed = False
                while not subscriber.queue.empty():
                    subscriber.queue.get_nowait()
                yield sse("resync", {})
                continue
            if item.id <= sent:  # already sent from the backlog
                continue
            yield sse("change", item.payload(), item.id)
    finally:
        hub.unsubscribe(subscriber)


@router.get("/events")
async def events(request: Request, user: dict = Depends(current_user)) -> StreamingResponse:
    state = request.app.state
    hub: EventHub = state.event_hub
    token = session_token(request)
    access = await run_in_threadpool(state.access_service.for_user, user)
    subscriber = hub.subscribe(asyncio.get_running_loop(), user, access)
    last = request.headers.get("last-event-id", "").strip()
    backlog = hub.since(int(last)) if last.isdigit() else []

    async def still_allowed():
        signed = await run_in_threadpool(state.auth_service.authenticate, token, touch=False)
        if signed is None or signed.user["mustChangePassword"]:
            return None
        return signed.user, await run_in_threadpool(state.access_service.for_user, signed.user)

    return StreamingResponse(
        event_stream(hub, subscriber, backlog, still_allowed, request.is_disconnected),
        media_type="text/event-stream",
        headers={"Cache-Control": "no-cache, no-store", "X-Accel-Buffering": "no"},
    )
