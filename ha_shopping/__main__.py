"""Run the shopping list: `python -m ha_shopping`.

Settings come from the environment:
  HA_URL        Home Assistant, e.g. http://home-assistant.home-assistant.svc:8123
  HA_TOKEN      a long-lived token of HA's "Shopping" user
  HA_ENTITY     the to-do list (default todo.shopping_list)
  DATA_DIR      where section picks and buying history are kept (default /data)
  PUBLIC_URL    the address the fridge's QR code opens (default: the request's)
  PORT          (default 8080)
"""

from __future__ import annotations

import os
from pathlib import Path
from urllib.parse import urlparse

import brick_observe

brick_observe.init("ha-shopping")

from .aisles import Aisles  # noqa: E402  (after init: modules log at import)
from .ha import HomeAssistant, Watcher  # noqa: E402
from .store import Store  # noqa: E402
from .web import Hub, ShoppingList, create_app  # noqa: E402

log = brick_observe.get_logger(__name__)


def main() -> None:
    url, token = os.environ["HA_URL"], os.environ["HA_TOKEN"]
    entity = os.environ.get("HA_ENTITY", "todo.shopping_list")
    data_dir = Path(os.environ.get("DATA_DIR", "/data"))
    data_dir.mkdir(parents=True, exist_ok=True)

    public_url = os.environ.get("PUBLIC_URL", "")
    port = int(os.environ.get("PORT", "8080"))

    brick_observe.instrument_requests({urlparse(url).hostname: "home-assistant"})
    ha = HomeAssistant(url, token, entity)
    shopping = ShoppingList(ha, Store(data_dir / "store.json"), Aisles.load(), Hub())
    watcher = Watcher(url, token, entity, on_change=shopping.changed)
    watcher.start()

    app = create_app(shopping, watcher_connected=lambda: watcher.connected, public_url=public_url)
    log.info("serving", port=port, entity_id=entity)
    app.run(host="0.0.0.0", port=port, threaded=True)


if __name__ == "__main__":
    main()
