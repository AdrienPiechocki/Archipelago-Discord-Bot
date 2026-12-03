import asyncio

import recap
from ap_client import DataPackage, SlotConnection
from storage import Store


async def noop(*args):
    pass


def connected_conn(slot, number, monkeypatch, items=(), status=None):
    async def run():
        conn = SlotConnection("host:1", slot, None, DataPackage(), noop)
        monkeypatch.setattr(conn, "_send", noop)
        await conn._handle({"cmd": "Connected", "team": 0, "slot": number, "slot_info": {},
                            "players": [{"team": 0, "slot": 1, "name": "Alice"}, {"team": 0, "slot": 2, "name": "Bob"}],
                            "checked_locations": [1], "missing_locations": [2, 3, 4]})
        await conn._handle({"cmd": "RoomUpdate", "checked_locations": [2]})
        await conn._handle({"cmd": "ReceivedItems", "index": 0, "items": list(items)})
        await conn._handle({"cmd": "SetReply", "key": f"_read_client_status_0_{number}", "value": status})
        return conn

    return asyncio.run(run())


def item(player, location=10, flags=0):
    return {"item": 1, "location": location, "player": player, "flags": flags}


def test_collect_and_format(monkeypatch):
    alice = connected_conn("Alice", 1, monkeypatch, [item(2, flags=4), item(1), item(0, -2)], status=30)
    hints = [("Alice", "Bob", True), ("Alice", "Bob", False)]
    stats = recap.collect([(10, "Alice"), (20, "Bob")], {"Alice": alice, "Bob": None}, {"Bob": 3}, hints)
    a, b = stats
    assert (a.checked, a.total, a.goal, a.received, a.from_others, a.traps, a.hints) == (2, 4, True, 2, 1, 1, 2)
    assert b.given == 1 and b.deaths == 3 and not b.known

    text = "\n".join(recap.format_recap(stats, {"Bob": 3, "Carl": 5}, hints, since=100.0))
    assert "**2/4** (50 %, hors release/collect)" in text and "**1/1**" in text and "dont 1 trouvé(s)" in text
    assert "Abonné au cimetière : <@20> (Bob) — 3" in text
    assert "progression indisponible" in text and "<t:100:f>" in text
    assert "Morts : **8**" in text
    assert "• **Carl** : 5 mort(s)\n• **Bob** (<@20>) : 3 mort(s)" in text  # slot non lié compris, trié par morts


def test_format_without_any_data():
    text = "\n".join(recap.format_recap(recap.collect([(1, "A")], {}, {}, []), {}, []))
    assert "Palmarès" not in text and "Locations" not in text and "DeathLink" not in text


def test_split_messages_respects_limit():
    messages = recap.split_messages(["x" * 100] * 50)
    assert len(messages) > 1 and all(len(m) <= 1900 for m in messages)
    assert "\n".join(messages).count("x") == 5000


def test_known_hints(tmp_path):
    store = Store(str(tmp_path / "data.json"))
    store.set_hint_messages(1, ("A", "B", "Sword", "Chest"), [(1, 2)])
    store.mark_hint_found(1, ("A", "B", "Sword", "Chest"))
    store.set_hint_messages(1, ("B", "A", "Bow", "Cave"), [(1, 3)])
    assert sorted(store.known_hints(1)) == [("A", "B", True), ("B", "A", False)]


def test_release_and_collect_are_not_counted(monkeypatch, tmp_path):
    store = Store(str(tmp_path / "data.json"))

    async def on_auto(conn, slot, location):
        store.add_auto_location(1, slot, location)

    alice = connected_conn("Alice", 1, monkeypatch, [item(2, 100)])
    alice.on_auto = on_auto

    def send(finder, receiver, location):
        return {"cmd": "PrintJSON", "type": "ItemSend", "receiving": receiver, "data": [],
                "item": {"item": 1, "location": location, "player": finder, "flags": 0}}

    async def run():
        await alice._handle(send(2, 1, 100))  # trouvé en jouant : compté
        await alice._handle({"cmd": "PrintJSON", "type": "Release", "team": 0, "slot": 2, "data": []})
        await alice._handle(send(2, 1, 101))
        await alice._handle({"cmd": "PrintJSON", "type": "Collect", "team": 0, "slot": 2, "data": []})
        await alice._handle(send(1, 2, 3))  # location d'Alice vidée par le collect de Bob
        await alice._handle({"cmd": "ReceivedItems", "index": 1, "items": [item(2, 101)]})
        await alice._handle({"cmd": "RoomUpdate", "checked_locations": [3]})

    asyncio.run(run())
    assert store.auto_locations(1) == {("Bob", 101), ("Alice", 3)}
    store.flush()
    auto = Store(str(tmp_path / "data.json")).auto_locations(1)
    a = recap.collect([(10, "Alice")], {"Alice": alice}, {}, [], auto)[0]
    assert (a.checked, a.total, a.received) == (2, 4, 1)


def test_recap_is_admin_only():
    import bot
    assert bot.recap_cmd.checks
