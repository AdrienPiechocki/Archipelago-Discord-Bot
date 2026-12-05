import asyncio

import pytest

import ap_client
from ap_client import APError, APManager, DataPackage, SlotConnection


async def noop(*args):
    pass


def make_conn(**kwargs):
    return SlotConnection("host:1", "Alice", None, DataPackage(), kwargs.pop("on_hint", noop), **kwargs)


def test_backoff_resets_after_successful_session(monkeypatch):
    delays = []
    outcomes = [False, False, False, True, False]  # True : la session a abouti avant de tomber

    async def run():
        conn = make_conn()

        async def session():
            if outcomes.pop(0):
                conn.connected.set()
            raise OSError("coupure")

        async def sleep(d):
            delays.append(d)
            if not outcomes:
                raise asyncio.CancelledError

        monkeypatch.setattr(conn, "_session", session)
        monkeypatch.setattr(conn, "_pause", sleep)
        conn.on_lost = lambda: lost.append(True)
        with pytest.raises(asyncio.CancelledError):
            await conn._run()

    lost = []
    asyncio.run(run())
    assert delays == [2, 4, 8, 2, 4] and len(lost) == 1


def test_retry_now_cuts_pause_short():
    async def run():
        conn = make_conn()
        asyncio.get_running_loop().call_soon(conn.retry_now)
        await asyncio.wait_for(conn._pause(60), 1)

    asyncio.run(run())


def test_room_info_reports_seed(monkeypatch):
    seeds = []

    async def on_seed(conn, seed):
        seeds.append(seed)

    async def run():
        conn = make_conn(on_seed=on_seed)
        monkeypatch.setattr(conn, "_send", noop)
        await conn._handle({"cmd": "RoomInfo", "version": {"major": 0, "minor": 6, "build": 0},
                            "games": [], "seed_name": "abc"})

    asyncio.run(run())
    assert seeds == ["abc"]


def test_set_hints_reports_found_and_tracks_hinted():
    seen = []

    async def on_hint(conn, info):
        seen.append(info)

    async def run():
        conn = make_conn(on_hint=on_hint)
        conn.my_slot = 1
        conn.slot_names = {1: "Alice", 2: "Bob"}
        await conn._set_hints([
            {"receiving_player": 1, "finding_player": 2, "location": 10, "item": 20, "found": True},
            {"receiving_player": 2, "finding_player": 1, "location": 11, "item": 21, "found": False},
        ])
        return conn

    conn = asyncio.run(run())
    assert [(h.receiver, h.finder, h.found) for h in seen] == [("Alice", "Bob", True)]
    assert conn._hinted_items == {20} and conn._hinted_locations == {11}


def test_received_items_incremental_and_resync(monkeypatch):
    sent = []

    async def send(*packets):
        sent.extend(packets)

    async def run():
        conn = make_conn()
        monkeypatch.setattr(conn, "_send", send)
        await conn._handle({"cmd": "ReceivedItems", "index": 0, "items": [{"item": 1}]})
        await conn._handle({"cmd": "ReceivedItems", "index": 1, "items": [{"item": 2}]})
        await conn._handle({"cmd": "ReceivedItems", "index": 5, "items": [{"item": 3}]})
        return conn

    conn = asyncio.run(run())
    assert conn._received == [1, 2]
    assert sent == [{"cmd": "Sync"}]


def fake_session(monkeypatch):
    """Remplace le réseau : le mot de passe "bad" est refusé, les autres sont acceptés."""
    async def session(self):
        if self.password == "bad":
            raise APError("Connexion refusée")
        self.connected.set()
        self.ready.set()
        await asyncio.Event().wait()

    monkeypatch.setattr(SlotConnection, "_session", session)


def test_connect_checked_keeps_old_connection_on_failure(monkeypatch):
    fake_session(monkeypatch)

    async def run():
        manager = APManager(noop)
        good = await manager.connect_checked(1, "host:1", "Alice", "good")
        with pytest.raises(APError):
            await manager.connect_checked(1, "host:1", "Alice", "bad")
        assert manager.get(1, "Alice") is good and good.alive
        new = await manager.connect_checked(1, "host:1", "Alice", "other")
        assert manager.get(1, "Alice") is new and not good.alive
        assert await manager.connect_checked(1, "host:1", "Alice", "other") is new
        await manager.drop(1, "Alice")

    asyncio.run(run())


def test_connect_checked_registers_nothing_on_first_failure(monkeypatch):
    fake_session(monkeypatch)

    async def run():
        manager = APManager(noop)
        with pytest.raises(APError):
            await manager.connect_checked(1, "host:1", "Alice", "bad")
        assert manager.conns == {}

    asyncio.run(run())


@pytest.mark.parametrize("source", ["Alice", "Ally"])
def test_deathlink_bounce_resolves_slot_name(source):
    deaths = []

    async def on_death(conn, slot, when, cause):
        deaths.append((slot, when, cause))

    async def run():
        conn = make_conn(on_death=on_death)
        conn.slot_names, conn.slot_aliases = {1: "Alice"}, {1: "Ally"}
        await conn._handle({"cmd": "Bounced", "tags": ["DeathLink"], "data": {"source": source, "time": 2.5, "cause": "lave"}})
        await conn._handle({"cmd": "Bounced", "tags": ["Autre"], "data": {"source": source}})

    asyncio.run(run())
    assert deaths == [("Alice", 2.5, "lave")]


def test_connect_packet_has_all_required_fields(monkeypatch):
    sent = []

    async def send(*packets):
        sent.extend(packets)

    async def run():
        conn = make_conn()
        monkeypatch.setattr(conn, "_send", send)
        await conn._connect_packet()

    asyncio.run(run())
    packet = sent[0]
    assert {"cmd", "password", "name", "version", "tags", "items_handling", "uuid", "game", "slot_data"} <= set(packet)
    assert packet["items_handling"] == 0b111 and "DeathLink" in packet["tags"]
