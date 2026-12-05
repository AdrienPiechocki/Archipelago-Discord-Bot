import asyncio
from types import SimpleNamespace

import discord
import pytest

import bot
from ap_client import HintInfo
from storage import Store

G = 1
HINT = HintInfo("Alice", "Bob", "Sword", "Chest", False)
KEY = ("Alice", "Bob", "Sword", "Chest")
FIRST = "\n-# Mort n°1 pour ce slot · 1 au total dans la partie"


class FakeChannel:
    id = 5

    def __init__(self, fail=False):
        self.fail, self.sent = fail, []

    async def send(self, text, **kwargs):
        if self.fail:
            raise discord.DiscordException("refusé")
        self.sent.append(text)
        return SimpleNamespace(id=len(self.sent))


@pytest.fixture
def store(tmp_path, monkeypatch):
    s = Store(str(tmp_path / "data.json"))
    s.set_server(G, "host:1", None, FakeChannel.id)
    monkeypatch.setattr(bot, "store", s)
    return s


@pytest.fixture
def client(store, monkeypatch):
    client = bot.ArchipelagoBot()
    client.channel = FakeChannel()
    monkeypatch.setattr(client, "get_channel", lambda cid: client.channel)
    return client


def test_hint_posted_once(client, store):
    async def run():
        await client.on_hint(G, None, HINT)
        await client.on_hint(G, None, HINT)

    asyncio.run(run())
    assert len(client.channel.sent) == 1
    assert store.get_hint_messages(G, KEY) == [(5, 1)]


@pytest.mark.parametrize("broken", [None, FakeChannel(fail=True)])
def test_hint_retried_after_failure(client, store, broken):
    working = client.channel

    async def run():
        client.channel = broken
        await client.on_hint(G, None, HINT)
        assert store.get_hint_messages(G, KEY) == []
        client.channel = working
        await client.on_hint(G, None, HINT)

    asyncio.run(run())
    assert len(working.sent) == 1


def test_new_seed_allows_same_hint_again(client, store):
    async def run():
        await client.on_seed(G, "first")
        await client.on_hint(G, None, HINT)
        await client.on_seed(G, "first")  # même partie (redémarrage de la room)
        await client.on_hint(G, None, HINT)
        assert len(client.channel.sent) == 1
        await client.on_seed(G, "second")
        await client.on_hint(G, None, HINT)

    asyncio.run(run())
    assert len(client.channel.sent) == 2


@pytest.mark.parametrize("mode, flags, relayed", [
    ("important", 0, False), ("important", 1, True), ("all", 0, True), ("none", 1, False)])
def test_log_item_filter(client, store, mode, flags, relayed):
    conn = SimpleNamespace(slot="Alice", connected=asyncio.Event())
    conn.connected.set()
    client.ap.conns[(G, "Alice")] = conn
    store.set_log_config(G, 5, mode)
    asyncio.run(client.on_log(G, conn, {"type": "ItemSend", "item": {"flags": flags}}, "envoi"))
    assert bool(client.log_queues.get(G)) == relayed


def test_flush_logs_sends_batch(client, store):
    store.set_log_config(G, 5, "all")
    client.log_queues[G] = ["a", "b"]
    asyncio.run(client.flush_logs(G))
    assert client.channel.sent == ["a\nb"] and client.log_queues[G] == []


def test_keepalive_notifies_down_then_up(client, store, monkeypatch):
    pings = []

    async def ping(http, url):
        pings.append(url)

    monkeypatch.setattr(bot, "ping_room", ping)
    store.set_room_url(G, "https://archipelago.gg/room/x")
    retries = []
    conn = SimpleNamespace(alive=True, ready=asyncio.Event(), connected=asyncio.Event(),
                           retry_now=lambda: retries.append(True))
    conn.ready.set()
    client.ap.conns[(G, "Alice")] = conn
    state = {}

    async def run():
        await client.keepalive_tick(None, G, state)
        await client.keepalive_tick(None, G, state)  # trop tôt pour revisiter la page
        conn.connected.set()
        await client.keepalive_tick(None, G, state)

    asyncio.run(run())
    assert len(pings) == 1 and len(client.channel.sent) == 2 and len(retries) == 2

    async def stops_again():
        conn.connected.clear()
        await client.keepalive_tick(None, G, state)  # nouvel arrêt : visite immédiate
        state["last_ping"] -= 20
        await client.keepalive_tick(None, G, state)  # début d'arrêt : on insiste
        state["down_since"] -= bot.KEEPALIVE_FAST_WINDOW
        state["last_ping"] -= 20
        await client.keepalive_tick(None, G, state)  # arrêt prolongé : visites espacées

    asyncio.run(stops_again())
    assert len(pings) == 3


@pytest.mark.parametrize("linked, who", [(True, "<@42>"), (False, "**Alice**")])
def test_deathlink_announced_once(client, store, monkeypatch, linked, who):
    monkeypatch.setattr(bot, "DEATH_MESSAGES", ["{who} est tombé"])
    if linked:
        store.link(G, 42, "Alice", None)
    store.set_deathlink_channel(G, 5)

    async def run():
        await client.on_death(G, "Alice", 1.0)
        await client.on_death(G, "Alice", 1.0)  # reçu par une autre connexion

    asyncio.run(run())
    assert client.channel.sent == [f"💀 {who} est tombé" + FIRST]


def test_deathlink_disabled(client, store):
    asyncio.run(client.on_death(G, "Alice", 1.0))
    assert client.channel.sent == []


@pytest.mark.parametrize("cause, suffix", [
    ("Alice est tombée\ndans la *lave*", "\n> Alice est tombée dans la \\*lave\\*"), ("   ", ""), (None, "")])
def test_deathlink_cause(client, store, monkeypatch, cause, suffix):
    monkeypatch.setattr(bot, "DEATH_MESSAGES", ["{who} est tombé"])
    store.set_deathlink_channel(G, 5)
    asyncio.run(client.on_death(G, "Alice", 1.0, cause))
    assert client.channel.sent == ["💀 **Alice** est tombé" + suffix + FIRST]


def test_death_messages_all_name_the_player():
    for message in bot.DEATH_MESSAGES:
        assert "<@42>" in message.format(who="<@42>")


def test_death_counter(client, store):
    store.set_deathlink_channel(G, 5)

    async def run():
        await client.on_seed(G, "first")
        await client.on_death(G, "Alice", 1.0)
        await client.on_death(G, "Bob", 2.0)
        await client.on_death(G, "Alice", 3.0)
        await client.on_death(G, "Alice", 3.0)  # doublon : pas compté
        await client.on_seed(G, "second")
        await client.on_death(G, "Alice", 4.0)

    asyncio.run(run())
    footers = [m.splitlines()[-1] for m in client.channel.sent]
    assert footers[2] == "-# Mort n°2 pour ce slot · 3 au total dans la partie"
    assert footers[3] == FIRST.strip()
    assert len(footers) == 4
