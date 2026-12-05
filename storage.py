"""Stockage JSON : config serveur par guilde + liens joueur Discord <-> slots Archipelago.

Un joueur Discord peut avoir plusieurs slots ; l'un d'eux est le slot "actif" (celui utilisé par défaut).
Format : links[user_id] = {"active": "Alice", "slots": [{"slot": "Alice", "password": None}, ...]}
"""
import json
import os
import time
from pathlib import Path
from typing import Iterator, Optional


class Store:
    def __init__(self, path: str = "data.json"):
        self.path = Path(path)
        self.data: dict = {"guilds": {}}
        self._dirty = False  # modifications en mémoire pas encore écrites (voir flush)
        if self.path.exists():
            self.data = json.loads(self.path.read_text())
        self._migrate()

    def _migrate(self):
        """Ancien format : links[user_id] = {"slot": ..., "password": ...}."""
        for g in self.data["guilds"].values():
            for uid, v in list(g["links"].items()):
                if "slots" not in v:
                    g["links"][uid] = {"active": v["slot"],
                                       "slots": [{"slot": v["slot"], "password": v.get("password")}]}

    def _save(self):
        tmp = self.path.with_suffix(".tmp")
        tmp.write_text(json.dumps(self.data, indent=2))
        os.chmod(tmp, 0o600)  # contient des mots de passe
        tmp.replace(self.path)
        self._dirty = False

    def flush(self):
        if self._dirty:
            self._save()

    def guild(self, gid: int) -> dict:
        return self.data["guilds"].setdefault(
            str(gid), {"host": None, "password": None, "channel": None, "links": {}})

    def reset_guild(self, gid: int):
        """Efface toute la config et tous les liens de la guilde."""
        self.data["guilds"].pop(str(gid), None)
        self._save()

    def guild_ids(self) -> list[int]:
        return [int(g) for g in self.data["guilds"]]

    def set_server(self, gid: int, host: str, password: Optional[str], channel: Optional[int]):
        self.guild(gid).update(host=host, password=password, channel=channel)
        self._save()

    def room_url_of(self, gid: int) -> Optional[str]:
        return self.guild(gid).get("room_url")

    def set_room_url(self, gid: int, url: Optional[str]):
        self.guild(gid)["room_url"] = url
        self._save()

    def log_config(self, gid: int) -> tuple[Optional[int], str]:
        """(salon des logs ou None, mode d'affichage des envois d'items : all / important / none)"""
        g = self.guild(gid)
        return g.get("log_channel"), g.get("log_items", "important")

    def set_log_config(self, gid: int, channel_id: Optional[int], items: str):
        g = self.guild(gid)
        g["log_channel"], g["log_items"] = channel_id, items
        self._save()

    def deathlink_channel(self, gid: int) -> Optional[int]:
        return self.guild(gid).get("deathlink_channel")

    def set_deathlink_channel(self, gid: int, channel_id: Optional[int]):
        self.guild(gid)["deathlink_channel"] = channel_id
        self._save()

    def add_death(self, gid: int, slot: str) -> tuple[int, int]:
        """Compte une mort ; renvoie (morts de ce slot, morts de tous les slots) pour la partie en cours."""
        deaths = self.guild(gid).setdefault("deaths", {})
        deaths[slot] = deaths.get(slot, 0) + 1
        self._save()
        return deaths[slot], sum(deaths.values())

    def deaths(self, gid: int) -> dict[str, int]:
        return dict(self.guild(gid).get("deaths", {}))

    def add_auto_location(self, gid: int, slot: str, location: int):
        """Location cochée par release/collect. Écriture différée : il en arrive des centaines d'un coup."""
        locations = self.guild(gid).setdefault("auto", {}).setdefault(slot, {})
        if str(location) not in locations:
            locations[str(location)] = 1
            self._dirty = True

    def auto_locations(self, gid: int) -> set[tuple[str, int]]:
        return {(slot, int(loc)) for slot, locs in self.guild(gid).get("auto", {}).items() for loc in locs}

    # --- fichiers envoyés par les joueurs (voir uploads.Library) ------

    def uploads(self, gid: int, kind: str) -> dict[str, dict]:
        """Métadonnées modifiables en place ; appeler `save` ensuite."""
        return self.guild(gid).setdefault(kind, {})

    def save(self):
        self._save()

    def uploads_open(self, gid: int) -> bool:
        return self.guild(gid).get("uploads_open", True)

    def set_uploads_open(self, gid: int, is_open: bool):
        self.guild(gid)["uploads_open"] = is_open
        self._save()

    def bot_channel(self, gid: int) -> Optional[int]:
        """Salon auquel le bot est restreint (/apchannel), ou None."""
        return self.guild(gid).get("bot_channel")

    def set_bot_channel(self, gid: int, channel_id: Optional[int]):
        self.guild(gid)["bot_channel"] = channel_id
        self._save()

    def message_channel(self, gid: int) -> Optional[int]:
        """Salon des messages du bot : celui de /apchannel, sinon celui de /apserver."""
        return self.bot_channel(gid) or self.guild(gid)["channel"]

    # --- message des participants ------------------------------------

    def participants_message(self, gid: int) -> Optional[tuple[int, int]]:
        """(salon, message) publié par /participants, ou None."""
        ref = self.guild(gid).get("participants_message")
        return tuple(ref) if ref else None

    def set_participants_message(self, gid: int, ref: Optional[tuple[int, int]]):
        self.guild(gid)["participants_message"] = list(ref) if ref else None
        self._save()

    # --- forum des hints ---------------------------------------------

    def forum_of(self, gid: int) -> Optional[int]:
        return self.guild(gid).get("forum")

    def set_forum(self, gid: int, forum_id: Optional[int]):
        g = self.guild(gid)
        if g.get("forum") != forum_id:
            g["threads"] = {}  # les posts appartiennent à l'ancien forum
        g["forum"] = forum_id
        self._save()

    def thread_of(self, gid: int, slot: str) -> Optional[int]:
        return self.guild(gid).get("threads", {}).get(slot)

    def set_thread(self, gid: int, slot: str, thread_id: Optional[int]):
        threads = self.guild(gid).setdefault("threads", {})
        if thread_id is None:
            threads.pop(slot, None)
        else:
            threads[slot] = thread_id
        self._save()

    # --- messages de hints (pour barrer ceux qui sont validés) -----------

    def set_seed(self, gid: int, seed: str) -> bool:
        """Mémorise la seed de la partie. Si elle a changé, oublie le suivi des hints et les stats, et renvoie True."""
        g = self.guild(gid)
        old = g.get("seed")
        if old == seed:
            return False
        g["seed"], g["seed_since"] = seed, time.time()
        if old:
            g.pop("hint_messages", None)
            g.pop("hint_found", None)
            g.pop("deaths", None)
            g.pop("auto", None)
        self._save()
        return bool(old)

    @staticmethod
    def _hint_key(receiver: str, finder: str, item: str, location: str) -> str:
        return "\x1f".join((receiver, finder, item, location))

    def set_hint_messages(self, gid: int, hint: tuple, refs: list[tuple[int, int]]):
        """refs : [(id du post/salon, id du message), ...] — un message par joueur concerné."""
        self.guild(gid).setdefault("hint_messages", {})[self._hint_key(*hint)] = [list(r) for r in refs]
        self._save()

    def is_hint_found(self, gid: int, hint: tuple) -> bool:
        return self._hint_key(*hint) in self.guild(gid).get("hint_found", [])

    def mark_hint_found(self, gid: int, hint: tuple):
        found = self.guild(gid).setdefault("hint_found", [])
        found.append(self._hint_key(*hint))
        self._save()

    def get_hint_messages(self, gid: int, hint: tuple) -> list[tuple[int, int]]:
        refs = self.guild(gid).get("hint_messages", {}).get(self._hint_key(*hint), [])
        if refs and isinstance(refs[0], int):  # ancien format : un seul [salon, message]
            refs = [refs]
        return [tuple(r) for r in refs]

    def known_hints(self, gid: int) -> list[tuple[str, str, bool]]:
        """(receveur, possesseur, trouvé) pour chaque hint posté ou validé pendant la partie."""
        g = self.guild(gid)
        found = set(g.get("hint_found", []))
        keys = found | set(g.get("hint_messages", {}))
        return [(*key.split("\x1f")[:2], key in found) for key in sorted(keys)]

    # --- liens --------------------------------------------------------

    def entries(self, gid: int) -> Iterator[tuple[int, dict]]:
        """Tous les (user_id, {"slot", "password"}) de la guilde."""
        for uid, link in self.guild(gid)["links"].items():
            for entry in link["slots"]:
                yield int(uid), entry

    def slots_of(self, gid: int, user_id: int) -> list[dict]:
        return self.guild(gid)["links"].get(str(user_id), {}).get("slots", [])

    def active_slot(self, gid: int, user_id: int) -> Optional[str]:
        return self.guild(gid)["links"].get(str(user_id), {}).get("active")

    def get_slot(self, gid: int, user_id: int, slot: Optional[str] = None) -> Optional[dict]:
        """Le slot demandé, ou le slot actif si `slot` est None."""
        slot = slot or self.active_slot(gid, user_id)
        return next((e for e in self.slots_of(gid, user_id) if e["slot"] == slot), None)

    def link(self, gid: int, user_id: int, slot: str, password: Optional[str]):
        link = self.guild(gid)["links"].setdefault(str(user_id), {"active": slot, "slots": []})
        link["slots"] = [e for e in link["slots"] if e["slot"] != slot] + [{"slot": slot, "password": password}]
        link["active"] = slot  # le dernier slot lié devient le slot actif
        self._save()

    def unlink(self, gid: int, user_id: int, slot: str) -> bool:
        links = self.guild(gid)["links"]
        link = links.get(str(user_id))
        if not link or not any(e["slot"] == slot for e in link["slots"]):
            return False
        link["slots"] = [e for e in link["slots"] if e["slot"] != slot]
        if not link["slots"]:
            del links[str(user_id)]
        elif link["active"] == slot:
            link["active"] = link["slots"][0]["slot"]
        self._save()
        return True

    def set_active(self, gid: int, user_id: int, slot: str) -> bool:
        link = self.guild(gid)["links"].get(str(user_id))
        if not link or not any(e["slot"] == slot for e in link["slots"]):
            return False
        link["active"] = slot
        self._save()
        return True

    def owner_of(self, gid: int, slot: str) -> Optional[int]:
        return next((uid for uid, e in self.entries(gid) if e["slot"] == slot), None)
