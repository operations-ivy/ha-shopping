import json
import tempfile
import unittest
from pathlib import Path

from ha_shopping.aisles import OTHER, Aisles, normalize
from ha_shopping.ha import COMPLETED, NEEDS_ACTION, Item, Watcher
from ha_shopping.store import Store
from ha_shopping.web import Hub, ShoppingList, create_app, split_items


class FakeHA:
    """Home Assistant's to-do services, in memory."""

    def __init__(self):
        self.list: list[Item] = []
        self.next = 0

    def items(self):
        return list(self.list)

    def add(self, summary):
        self.next += 1
        self.list.append(Item(str(self.next), summary, NEEDS_ACTION))

    def _replace(self, uid, **changes):
        self.list = [Item(i.uid, changes.get("summary", i.summary), changes.get("status", i.status))
                     if i.uid == uid else i for i in self.list]

    def rename(self, uid, summary):
        self._replace(uid, summary=summary)

    def set_done(self, uid, done):
        self._replace(uid, status=COMPLETED if done else NEEDS_ACTION)

    def remove(self, uids):
        self.list = [i for i in self.list if i.uid not in uids]

    def remove_completed(self):
        self.list = [i for i in self.list if not i.done]


class TestAisles(unittest.TestCase):
    def setUp(self):
        self.aisles = Aisles.load()

    def test_guesses_by_whole_word(self):
        self.assertEqual(self.aisles.guess("Bananas"), "produce")
        self.assertEqual(self.aisles.guess("2 x Milk"), "dairy & eggs")
        self.assertEqual(self.aisles.guess("Ice cream"), "dairy & eggs")
        self.assertEqual(self.aisles.guess("paper towels"), "household")
        self.assertEqual(self.aisles.guess("watermelon"), "produce")  # not "water"
        self.assertEqual(self.aisles.guess("gift card"), OTHER)

    def test_a_pick_wins_over_the_guess(self):
        self.assertEqual(self.aisles.section("Milk", {"milk": "frozen"}), "frozen")
        self.assertEqual(self.aisles.section("Milk", {"milk": "no such aisle"}), "dairy & eggs")

    def test_normalize(self):
        self.assertEqual(normalize("  2 x Milk! "), "milk")
        self.assertEqual(normalize("Half and Half"), "half and half")


class TestStore(unittest.TestCase):
    def test_remembers_across_restarts(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "store.json"
            store = Store(path)
            store.pick("Oat milk", "dairy & eggs")
            for _ in range(3):
                store.record_bought("Eggs")
            store.record_bought("Oat milk")
            again = Store(path)
            self.assertEqual(again.picked, {"oat milk": "dairy & eggs"})
            self.assertEqual(again.suggestions(exclude=set()), ["Eggs", "Oat milk"])
            self.assertEqual(again.suggestions(exclude={"eggs"}), ["Oat milk"])

    def test_unreadable_file_starts_empty(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "store.json"
            path.write_text("{not json")
            self.assertEqual(Store(path).bought, {})


class TestSplit(unittest.TestCase):
    def test_commas_semicolons_lines(self):
        self.assertEqual(split_items("milk, eggs;bread\nhalf and half."), ["milk", "eggs", "bread", "half and half"])
        self.assertEqual(split_items(" , ,"), [])


class TestApp(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.ha = FakeHA()
        self.hub = Hub()
        self.shopping = ShoppingList(self.ha, Store(Path(self.tmp.name) / "s.json"), Aisles.load(), self.hub)
        # No websocket in tests: every change refreshes from the fake.
        self.client = create_app(self.shopping, watcher_connected=lambda: False).test_client()

    def tearDown(self):
        self.tmp.cleanup()

    def listing(self):
        return self.client.get("/api/list").get_json()

    def test_add_several_and_group(self):
        reply = self.client.post("/api/items", json={"text": "Milk, bananas, gift card"})
        self.assertEqual(reply.status_code, 201)
        sections = {i["summary"]: i["section"] for i in self.listing()["items"]}
        self.assertEqual(sections, {"Milk": "dairy & eggs", "bananas": "produce", "gift card": OTHER})

    def test_empty_add_is_refused(self):
        self.assertEqual(self.client.post("/api/items", json={"text": " , "}).status_code, 400)

    def test_check_off_then_buy_again(self):
        self.client.post("/api/items", json={"text": "Eggs"})
        uid = self.listing()["items"][0]["uid"]
        self.client.patch(f"/api/items/{uid}", json={"done": True})
        view = self.listing()
        self.assertTrue(view["items"][0]["done"])
        self.assertEqual(view["suggestions"], ["Eggs"])
        # Adding it again brings the checked-off item back, not a second copy.
        self.client.post("/api/items", json={"text": "eggs"})
        view = self.listing()
        self.assertEqual(len(view["items"]), 1)
        self.assertFalse(view["items"][0]["done"])
        self.assertEqual(view["suggestions"], [])

    def test_move_to_a_section_sticks(self):
        self.client.post("/api/items", json={"text": "Tofu"})
        uid = self.listing()["items"][0]["uid"]
        self.assertEqual(self.client.patch(f"/api/items/{uid}", json={"section": "nowhere"}).status_code, 400)
        self.client.patch(f"/api/items/{uid}", json={"section": "produce"})
        self.client.delete(f"/api/items/{uid}")
        self.client.post("/api/items", json={"text": "tofu"})
        self.assertEqual(self.listing()["items"][0]["section"], "produce")

    def test_unknown_item_is_404(self):
        self.assertEqual(self.client.patch("/api/items/nope", json={"done": True}).status_code, 404)
        self.assertEqual(self.client.delete("/api/items/nope").status_code, 404)

    def test_clear_done(self):
        self.client.post("/api/items", json={"text": "a, b"})
        uid = self.listing()["items"][0]["uid"]
        self.client.patch(f"/api/items/{uid}", json={"done": True})
        self.client.post("/api/clear-done")
        self.assertEqual([i["summary"] for i in self.listing()["items"]], ["b"])

    def test_changes_reach_open_pages(self):
        q = self.hub.subscribe()
        self.client.post("/api/items", json={"text": "Bread"})
        self.assertEqual(json.loads(q.get(timeout=1))["items"][0]["summary"], "Bread")

    def test_a_stalled_page_blocks_no_one(self):
        stalled = self.hub.subscribe()
        for n in range(60):  # past the queue's 50: must not block
            self.hub.publish(str(n))
        self.assertEqual(stalled.qsize(), 50)
        fresh = self.hub.subscribe()
        self.hub.publish("next")
        self.assertEqual(fresh.get(timeout=1), "next")

    def test_page_qr_and_health(self):
        self.assertEqual(self.client.get("/").status_code, 200)
        self.assertEqual(self.client.get("/qr").status_code, 200)
        svg = self.client.get("/qr.svg")
        self.assertEqual(svg.mimetype, "image/svg+xml")
        self.assertEqual(self.client.get("/health").data, b"OK")


class TestWatcher(unittest.TestCase):
    def test_events_update_the_list(self):
        seen = []
        watcher = Watcher("http://ha:8123", "t", "todo.shopping_list", on_change=seen.append)
        self.assertEqual(watcher.ws_url, "ws://ha:8123/api/websocket")
        watcher._handle({"type": "result", "success": True, "id": 1})
        watcher._handle({"type": "event", "id": 1, "event": {"items": [
            {"uid": "1", "summary": "Milk", "status": "needs_action"}]}})
        self.assertEqual(seen, [[Item("1", "Milk", NEEDS_ACTION)]])
        with self.assertRaises(ConnectionError):
            watcher._handle({"type": "result", "success": False, "error": {"code": "not_found"}})

    def test_https_becomes_wss(self):
        watcher = Watcher("https://ha.example/", "t", "todo.x", on_change=print)
        self.assertEqual(watcher.ws_url, "wss://ha.example/api/websocket")


if __name__ == "__main__":
    unittest.main()
