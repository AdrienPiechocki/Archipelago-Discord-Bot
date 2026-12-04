import asyncio

import bot as botmod
from jobs import Result
from storage import Store
from upload_commands import Uploads, format_participants
from uploads import Library

from test_uploads import apworld


class FakeRunner:
    def __init__(self, result):
        self.result, self.calls = result, 0

    async def run(self, yamls, apworlds, full):
        self.calls += 1
        return self.result


def cog(tmp_path, result):
    return Uploads(botmod.bot, Library(Store(str(tmp_path / "d.json")), tmp_path / "up"), FakeRunner(result))


def test_yaml_waits_for_pending_apworld(tmp_path):
    c = cog(tmp_path, Result(ok=True))
    key = c.library.add_yaml(1, 10, "a.yaml", b"name: A\ngame: My Quest\n")
    _, meta = c.library.add_apworld(1, 10, "quest.apworld", apworld())
    text, _ = asyncio.run(c.check_yaml(1, key))
    assert text.startswith("⏳") and c.runner.calls == 0
    c.library.approve(1, "quest", meta["sha"][:12])
    text, _ = asyncio.run(c.check_yaml(1, key))
    assert text.startswith("✅") and c.library.yamls(1)[key]["status"] == "ok"


def test_yaml_failure(tmp_path):
    c = cog(tmp_path, Result(ok=False, error="boom", log="trace"))
    key = c.library.add_yaml(1, 10, "a.yaml", b"name: A\ngame: X\n")
    text, files = asyncio.run(c.check_yaml(1, key))
    assert "boom" in text and files[0].filename == "generation.log"
    assert c.library.yamls(1)[key]["status"] == "failed"


def test_commands_register(tmp_path):
    async def go():
        await botmod.bot.add_cog(cog(tmp_path, Result(ok=True)))
        tree = botmod.bot.tree
        names = {c.name for c in tree.get_commands()}
        payload = [c.to_dict(tree) for c in tree.get_commands()]
        await botmod.bot.remove_cog("Uploads")
        return names, payload

    names, _ = asyncio.run(go())
    assert {"yaml", "apworld", "generate", "participants", "apserver"} <= names


def test_participants_counts_each_world(tmp_path):
    c = cog(tmp_path, Result(ok=True))
    c.library.add_yaml(1, 10, "a.yaml", b"name: A\ngame: Celeste\n---\nname: B\ngame: Hollow Knight\n")
    c.library.add_yaml(1, 11, "c.yaml", b"name: C\ngame: Celeste\n")
    c.library.add_yaml(1, 11, "d.yaml", b"name: D\ngame: {Celeste: 1, Doom: 1}\n")
    text = "\n".join(format_participants(c.library.worlds(1)))
    assert text.startswith("**2 joueurs · 4 jeux** (2 titres différents)")
    assert "<@10> (2 jeux)\n▫️ **Celeste** — A\n▫️ **Hollow Knight** — B" in text
    assert "**Celeste ou Doom** — D" in text
