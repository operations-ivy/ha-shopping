"""Home Assistant's to-do list: its REST services, and its websocket for changes.

Home Assistant keeps the list; this module only reads and changes it. The
Watcher holds the latest items and calls back whenever HA reports a change, so
every open page updates within a second of any device (this app, HA's own UI,
a voice assistant) changing the list.
"""

from __future__ import annotations

import json
import threading
import time
from collections.abc import Callable
from dataclasses import dataclass

import brick_observe
import requests
import websocket

log = brick_observe.get_logger(__name__)

NEEDS_ACTION = "needs_action"
COMPLETED = "completed"


@dataclass(frozen=True)
class Item:
    uid: str
    summary: str
    status: str

    @property
    def done(self) -> bool:
        return self.status == COMPLETED

    @classmethod
    def from_ha(cls, raw: dict) -> Item:
        return cls(uid=raw["uid"], summary=raw["summary"], status=raw.get("status", NEEDS_ACTION))


class HomeAssistant:
    """The to-do services of one list, over HA's REST API."""

    def __init__(self, url: str, token: str, entity_id: str, timeout: float = 10):
        self.url = url.rstrip("/")
        self.entity_id = entity_id
        self.timeout = timeout
        self.session = requests.Session()
        self.session.headers["Authorization"] = f"Bearer {token}"

    def _call(self, service: str, response: bool = False, **data) -> dict:
        url = f"{self.url}/api/services/todo/{service}" + ("?return_response" if response else "")
        reply = self.session.post(url, json={"entity_id": self.entity_id, **data}, timeout=self.timeout)
        reply.raise_for_status()
        return reply.json()

    def items(self) -> list[Item]:
        body = self._call("get_items", response=True)
        return [Item.from_ha(raw) for raw in body["service_response"][self.entity_id]["items"]]

    def add(self, summary: str) -> None:
        self._call("add_item", item=summary)

    def rename(self, uid: str, summary: str) -> None:
        self._call("update_item", item=uid, rename=summary)

    def set_done(self, uid: str, done: bool) -> None:
        self._call("update_item", item=uid, status=COMPLETED if done else NEEDS_ACTION)

    def remove(self, uids: list[str]) -> None:
        self._call("remove_item", item=uids)

    def remove_completed(self) -> None:
        self._call("remove_completed_items")


class Watcher:
    """Follows the list over HA's websocket (`todo/item/subscribe`).

    `items` is the latest list (None until HA first answers). `on_change` runs
    on the watcher's thread with the new list. It reconnects on its own, backing
    off up to a minute; `connected` says whether it's subscribed right now.
    """

    def __init__(self, url: str, token: str, entity_id: str, on_change: Callable[[list[Item]], None]):
        self.ws_url = url.rstrip("/").replace("http", "ws", 1) + "/api/websocket"
        self.token = token
        self.entity_id = entity_id
        self.on_change = on_change
        self.items: list[Item] | None = None
        self.connected = False
        self._stop = threading.Event()

    def start(self) -> threading.Thread:
        thread = threading.Thread(target=self._run, name="ha-watcher", daemon=True)
        thread.start()
        return thread

    def stop(self) -> None:
        self._stop.set()

    def _run(self) -> None:
        delay = 1.0
        while not self._stop.is_set():
            try:
                self._follow()
                delay = 1.0
            except Exception as error:  # any failure: log, wait, reconnect
                log.warning("home assistant websocket dropped", error=str(error), retry_in=delay)
            self.connected = False
            self._stop.wait(delay)
            delay = min(delay * 2, 60.0)

    def _follow(self) -> None:
        conn = websocket.create_connection(self.ws_url, timeout=90)
        try:
            self._handshake(conn)
            conn.send(json.dumps({"id": 1, "type": "todo/item/subscribe", "entity_id": self.entity_id}))
            self.connected = True
            log.info("following the list", entity_id=self.entity_id)
            last_ping = time.monotonic()
            conn.settimeout(30)
            while not self._stop.is_set():
                try:
                    message = json.loads(conn.recv())
                except websocket.WebSocketTimeoutException:
                    message = None
                if message:
                    self._handle(message)
                if time.monotonic() - last_ping > 30:
                    conn.send(json.dumps({"id": 2 + int(last_ping), "type": "ping"}))
                    last_ping = time.monotonic()
        finally:
            conn.close()

    def _handshake(self, conn: websocket.WebSocket) -> None:
        hello = json.loads(conn.recv())
        if hello.get("type") != "auth_required":
            raise ConnectionError(f"unexpected greeting {hello.get('type')!r}")
        conn.send(json.dumps({"type": "auth", "access_token": self.token}))
        answer = json.loads(conn.recv())
        if answer.get("type") != "auth_ok":
            raise ConnectionError("home assistant refused the token")

    def _handle(self, message: dict) -> None:
        match message:
            case {"type": "result", "success": False, "error": error}:
                raise ConnectionError(f"subscribe failed: {error}")
            case {"type": "event", "event": {"items": list() as raw}}:
                self.items = [Item.from_ha(item) for item in raw]
                self.on_change(self.items)
