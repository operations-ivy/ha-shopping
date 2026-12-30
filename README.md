# ha-shopping

A shopping list page for phones and desktops, at
`https://shopping.brick.nozdormu.cloud` (home Wi-Fi only until
brick-k8s-config#156). Home Assistant keeps the list (`todo.shopping_list`,
its Shopping List integration); this app is a front end to it, so anything
that changes the list (this page, HA's own UI, the CYD panel, a voice
assistant) shows up everywhere within a second.

- **Add:** one box; commas, semicolons or new lines add several at once
  ("milk, eggs, bread"). Adding something already checked off puts it back
  instead of adding a copy.
- **Aisles:** items are grouped by store section, in walking order
  (`ha_shopping/aisles.yaml`: sections and the words that place an item).
  Tap an item's section label to move it; the app remembers that for the
  item from then on.
- **Bought / buy again:** checked-off items stay under "Bought" until
  "Clear bought". "Buy again" offers the things bought most often that
  aren't on the list; one tap adds one.
- **Live:** the page follows the list over server-sent events; the app
  follows Home Assistant over its websocket (`todo/item/subscribe`). The
  last list is kept in the browser, so a page opened with no connection
  still shows it.
- **Fridge card:** `/qr` is a printable card with a QR code to the page,
  for anyone who'd rather not type an address.

Retro CRT look (homelab-context `docs/theme.md`), Terminus bundled
(`ha_shopping/static/fonts`, SIL OFL).

## How it runs

`k8s_config/`, namespace `ha-shopping`, deployed by Argo CD:

- One pod on brick2000 (`chuck.io/storage-node`), `Recreate`, with a 64Mi
  local-path volume for `/data/store.json`: section picks and how often
  each thing was bought. Everything else is Home Assistant's.
- Home Assistant at `http://home-assistant.home-assistant.svc.cluster.local`
  as its **Shopping** user (not an administrator, local only). The token is
  the `ha-shopping` Secret, sealed in brick-k8s-secrets (`ha-shopping/`).
  HA uses host networking, so the NetworkPolicy allows the nodes' wired
  segment (10.77.0.0/24) on port 8123, whichever node HA is on.
- Logs, metrics (`/metrics`, a PodMonitor) and traces through brick-observe.
  Item names are never logged or exported.

Settings (environment): `HA_URL`, `HA_TOKEN`, `HA_ENTITY` (default
`todo.shopping_list`), `DATA_DIR` (default `/data`), `PUBLIC_URL` (the QR
code's address), `PORT` (default 8080).

## API

| | |
| --- | --- |
| `GET /api/list` | `{sections, items: [{uid, summary, done, section}], suggestions}` |
| `POST /api/items` `{text}` | adds every item in `text` |
| `PATCH /api/items/<uid>` `{done?, summary?, section?}` | check off or back, rename, move |
| `DELETE /api/items/<uid>` | |
| `POST /api/clear-done` | removes the checked-off items |
| `GET /api/events` | server-sent events: `list`, the whole view, on every change |

## Develop

```sh
poetry install
poetry run python -m unittest discover -s tests
HA_URL=https://homeassistant.brick.nozdormu.cloud HA_TOKEN=... DATA_DIR=/tmp/shop PORT=8099 \
  poetry run python -m ha_shopping
```

## Release

Like the other apps (homelab-context `docs/delivery.md`): the image is built
by brick-cicd-config's `build-image` job (`IMAGE=whitepatrick/ha-shopping`),
then `k8s_config/kustomization.yaml`'s `newTag`, `pyproject.toml` and
`ha_shopping/__init__.py` move to the new version in one PR.
