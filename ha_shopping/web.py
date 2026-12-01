"""The page and its JSON API, and live updates over server-sent events."""

from __future__ import annotations

import io
import json
import queue
import re
import threading
from collections.abc import Callable, Iterator
from pathlib import Path

import brick_observe
import segno
from flask import Flask, Response, abort, jsonify, request, send_from_directory

from .aisles import Aisles, normalize
from .ha import HomeAssistant, Item
from .store import Store

log = brick_observe.get_logger(__name__)

# "milk, eggs; bread" or one per line: three items. Not "and": "half and half".
SPLIT = re.compile(r"\s*[,;\n]\s*")
STATIC = Path(__file__).parent / "static"


def split_items(text: str) -> list[str]:
    return [name for part in SPLIT.split(text) if (name := part.strip(" ."))]


class Hub:
    """Fans each new list out to every open page (one queue per page)."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._queues: set[queue.Queue[str]] = set()

    def publish(self, payload: str) -> None:
        with self._lock:
            for q in self._queues:
                try:
                    q.put_nowait(payload)
                except queue.Full:
                    pass  # a stalled page: each event is the whole list, so it catches up on the next

    def subscribe(self) -> queue.Queue[str]:
        q: queue.Queue[str] = queue.Queue(maxsize=50)
        with self._lock:
            self._queues.add(q)
        return q

    def unsubscribe(self, q: queue.Queue[str]) -> None:
        with self._lock:
            self._queues.discard(q)

    @property
    def listeners(self) -> int:
        with self._lock:
            return len(self._queues)


class ShoppingList:
    """The list as the page sees it: HA's items with sections, plus suggestions."""

    def __init__(self, ha: HomeAssistant, store: Store, aisles: Aisles, hub: Hub) -> None:
        self.ha = ha
        self.store = store
        self.aisles = aisles
        self.hub = hub
        # Written by Flask's threads and the watcher's: one reference assignment
        # at a time, so no lock is needed.
        self.cached: list[Item] | None = None

    def items(self) -> list[Item]:
        if self.cached is None:
            self.cached = self.ha.items()
        return self.cached

    def changed(self, items: list[Item]) -> None:
        """A new list from HA (the watcher): remember it, send it to every page."""
        self.cached = items
        self.hub.publish(json.dumps(self.view()))

    def refresh(self) -> None:
        """After a change made here, when the websocket isn't there to report it."""
        self.changed(self.ha.items())

    def view(self) -> dict:
        items = self.items()
        wanted = {normalize(i.summary) for i in items if not i.done}
        return {
            "sections": self.aisles.order,
            "items": [
                {"uid": i.uid, "summary": i.summary, "done": i.done,
                 "section": self.aisles.section(i.summary, self.store.picked)}
                for i in items
            ],
            "suggestions": self.store.suggestions(exclude=wanted),
        }

    def add(self, text: str) -> list[str]:
        current = {normalize(i.summary): i for i in self.items()}
        added = []
        for name in split_items(text):
            existing = current.get(normalize(name))
            if existing and existing.done:
                self.ha.set_done(existing.uid, False)  # back on the list, not a second copy
            elif not existing:
                self.ha.add(name)
            added.append(name)
        return added

    def set_done(self, uid: str, done: bool) -> None:
        item = self._find(uid)
        self.ha.set_done(uid, done)
        if done:
            self.store.record_bought(item.summary)

    def rename(self, uid: str, summary: str) -> None:
        self._find(uid)
        self.ha.rename(uid, summary)

    def pick_section(self, uid: str, section: str) -> None:
        if section not in self.aisles.order:
            abort(400, "no such section")
        self.store.pick(self._find(uid).summary, section)
        self.changed(self.items())  # sections are ours, not HA's: no HA event follows

    def remove(self, uid: str) -> None:
        self._find(uid)
        self.ha.remove([uid])

    def clear_done(self) -> None:
        self.ha.remove_completed()

    def _find(self, uid: str) -> Item:
        for item in self.items():
            if item.uid == uid:
                return item
        abort(404, "no such item")


def create_app(shopping: ShoppingList, watcher_connected: Callable[[], bool] = lambda: True,
               public_url: str = "") -> Flask:
    app = Flask(__name__, static_folder=None)
    brick_observe.flask.instrument(app)

    def after_change() -> None:
        if not watcher_connected():
            shopping.refresh()

    @app.get("/")
    def page():
        return send_from_directory(STATIC, "index.html")

    @app.get("/static/<path:name>")
    def assets(name: str):
        return send_from_directory(STATIC, name)

    @app.get("/qr")
    def qr_page():
        """A printable card for the fridge: the page's address as a QR code."""
        return send_from_directory(STATIC, "qr.html")

    @app.get("/qr.svg")
    def qr_svg():
        svg = io.BytesIO()
        segno.make(public_url or request.host_url, error="m").save(
            svg, kind="svg", scale=12, dark="#000000", light="#ffffff", border=2)
        return Response(svg.getvalue(), mimetype="image/svg+xml")

    @app.get("/api/list")
    def get_list():
        return jsonify(shopping.view())

    @app.post("/api/items")
    def add_items():
        text = (request.get_json(silent=True) or {}).get("text", "")
        added = shopping.add(text)
        if not added:
            abort(400, "nothing to add")
        log.info("items added", count=len(added))
        after_change()
        return jsonify({"added": added}), 201

    @app.patch("/api/items/<uid>")
    def update_item(uid: str):
        body = request.get_json(silent=True) or {}
        if "done" in body:
            shopping.set_done(uid, bool(body["done"]))
        if body.get("summary", "").strip():
            shopping.rename(uid, body["summary"].strip())
        if "section" in body:
            shopping.pick_section(uid, body["section"])
        after_change()
        return jsonify({"ok": True})

    @app.delete("/api/items/<uid>")
    def delete_item(uid: str):
        shopping.remove(uid)
        after_change()
        return jsonify({"ok": True})

    @app.post("/api/clear-done")
    def clear_done():
        shopping.clear_done()
        after_change()
        return jsonify({"ok": True})

    @app.get("/api/events")
    def events():
        q = shopping.hub.subscribe()

        def stream() -> Iterator[str]:
            try:
                yield f"event: list\ndata: {json.dumps(shopping.view())}\n\n"
                while True:
                    try:
                        yield f"event: list\ndata: {q.get(timeout=25)}\n\n"
                    except queue.Empty:
                        yield ": keepalive\n\n"
            finally:
                shopping.hub.unsubscribe(q)

        return Response(stream(), mimetype="text/event-stream",
                        headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"})

    @app.get("/health")
    def health():
        return "OK"

    return app
