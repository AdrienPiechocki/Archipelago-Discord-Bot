"""Fichiers envoyés par les joueurs : validation et rangement sur disque.

Rien ici n'exécute le contenu d'un APWORLD : on lit seulement l'index du zip et son manifeste.
Les métadonnées sont dans data.json (voir Store), les fichiers dans <racine>/<guilde>/{yaml,apworld}/.
"""
import hashlib
import io
import json
import re
import shutil
import time
import zipfile
from dataclasses import dataclass
from pathlib import Path
from typing import Optional

import yaml

from storage import Store

MAX_YAML_SIZE = 256 * 1024
MAX_APWORLD_SIZE = 50 * 1024 * 1024
MAX_MANIFEST_SIZE = 64 * 1024


class UploadError(Exception):
    """Fichier refusé ; le message est destiné au joueur."""


@dataclass
class YamlInfo:
    names: list[str]  # noms de slots déclarés
    games: list[str]  # jeux possibles (plusieurs si le jeu est tiré au sort)
    worlds: list[tuple[list[str], list[str]]]  # (noms, jeux possibles) de chaque document : un monde chacun


def digest(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def inspect_yaml(data: bytes) -> YamlInfo:
    if len(data) > MAX_YAML_SIZE:
        raise UploadError(f"YAML trop gros ({MAX_YAML_SIZE // 1024} Ko maximum).")
    try:
        docs = [d for d in yaml.safe_load_all(data.decode("utf-8-sig")) if d is not None]
    except UnicodeDecodeError:
        raise UploadError("Le fichier n'est pas un texte UTF-8.")
    except (yaml.YAMLError, RecursionError, ValueError) as e:
        raise UploadError(f"YAML illisible : {str(e)[:800]}")
    if not docs:
        raise UploadError("Le fichier est vide.")
    worlds = []
    for doc in docs:
        if not isinstance(doc, dict):
            raise UploadError("Ce n'est pas un YAML de joueur Archipelago (clés `name` et `game` attendues).")
        name, game = doc.get("name"), doc.get("game")
        if not name or not game:
            raise UploadError("Il manque la clé `name` ou `game`.")
        # name et game peuvent être des tirages pondérés : {"valeur": poids}
        names = [str(n) for n in (name if isinstance(name, (dict, list)) else [name])]
        if isinstance(game, dict):
            games = [str(g) for g, weight in game.items() if weight != 0]
        else:
            games = [str(g) for g in (game if isinstance(game, list) else [game])]
        worlds.append((names, games))
    return YamlInfo(list(dict.fromkeys(n for names, _ in worlds for n in names)),
                    list(dict.fromkeys(g for _, games in worlds for g in games)), worlds)


def yaml_stem(filename: str) -> str:
    path = Path(filename)
    if path.suffix.lower() not in (".yaml", ".yml"):
        raise UploadError("Le fichier doit se terminer par `.yaml` ou `.yml`.")
    return re.sub(r"[^A-Za-z0-9_.-]", "_", path.stem)[:60].strip(".") or "joueur"


def apworld_name(filename: str) -> str:
    """Le nom de fichier d'un APWORLD est le nom du module Python : on ne le réécrit pas, on le vérifie."""
    match = re.fullmatch(r"([A-Za-z0-9_]{1,64})\.apworld", filename)
    if not match:
        raise UploadError("Nom de fichier invalide : il doit ressembler à `mon_jeu.apworld` (lettres, chiffres "
                          "et `_`). Un fichier renommé par le navigateur, comme `jeu (1).apworld`, ne marche pas.")
    return match[1]


def inspect_apworld(name: str, data: bytes) -> Optional[str]:
    """Vérifie la structure du zip ; renvoie le nom du jeu indiqué par le manifeste, s'il y en a un."""
    if len(data) > MAX_APWORLD_SIZE:
        raise UploadError(f"APWORLD trop gros ({MAX_APWORLD_SIZE // 1024 // 1024} Mo maximum).")
    try:
        with zipfile.ZipFile(io.BytesIO(data)) as zf:
            files = set(zf.namelist())
            if not files & {f"{name}/__init__.py", f"{name}/__init__.pyc"}:
                raise UploadError(f"APWORLD invalide : le zip doit contenir `{name}/__init__.py` "
                                  "(le dossier porte le même nom que le fichier).")
            manifest = f"{name}/archipelago.json"
            if manifest not in files or zf.getinfo(manifest).file_size > MAX_MANIFEST_SIZE:
                return None
            try:
                game = json.loads(zf.read(manifest)).get("game")
            except (ValueError, AttributeError, RecursionError):
                return None
            return game[:100] if isinstance(game, str) else None
    except (zipfile.BadZipFile, NotImplementedError, RuntimeError):
        raise UploadError("APWORLD invalide : ce n'est pas un zip lisible.")


class Library:
    def __init__(self, store: Store, root: Path):
        self.store = store
        self.root = Path(root)
        self._migrate()

    def _migrate(self):
        """Ancien format avec validation admin : APWORLD rangés en "approved" et "pending"."""
        changed = False
        for gid in self.store.guild_ids():
            guild = self.store.guild(gid)
            for state in ("approved", "pending"):  # un envoi en attente est plus récent que la version validée
                for name, meta in guild.pop(f"apworlds_{state}", {}).items():
                    changed = True
                    current = self.apworlds(gid).get(name)
                    source = self.root / str(gid) / state / f"{name}.apworld"
                    if source.is_file() and (not current or current["owner"] == meta["owner"]):
                        source.replace(self.apworld_path(gid, name))
                        self.apworlds(gid)[name] = meta
            for meta in guild.get("yamls", {}).values():
                if meta["status"] == "waiting":
                    meta["status"], changed = "unchecked", True
        if changed:
            self.store.save()

    def _dir(self, gid: int, kind: str) -> Path:
        path = self.root / str(int(gid)) / kind
        path.mkdir(parents=True, exist_ok=True, mode=0o700)
        return path

    # --- YAML ---------------------------------------------------------

    def yamls(self, gid: int) -> dict[str, dict]:
        return self.store.uploads(gid, "yamls")

    def yaml_path(self, gid: int, key: str) -> Path:
        return self._dir(gid, "yaml") / key

    def add_yaml(self, gid: int, uid: int, filename: str, data: bytes) -> str:
        """Enregistre (ou remplace) un YAML ; renvoie sa clé, qui est aussi son nom de fichier."""
        info = inspect_yaml(data)
        # préfixe par joueur : pas de collision, et jamais "meta.yaml"/"weights.yaml" (spéciaux pour Archipelago)
        key = f"{uid}_{yaml_stem(filename)}.yaml"
        yamls = self.yamls(gid)
        for other, meta in yamls.items():
            # les noms avec {player}, {NUMBER}... sont complétés à la génération
            taken = [n for n in info.names if "{" not in n and n in meta["names"]]
            if other != key and taken:
                raise UploadError(f"Le nom de slot `{taken[0][:50]}` est déjà pris par un autre YAML.")
        self.yaml_path(gid, key).write_bytes(data)
        yamls[key] = {"owner": uid, "names": info.names, "games": info.games, "sha": digest(data),
                      "status": "unchecked", "time": time.time()}
        self.store.save()
        return key

    def worlds(self, gid: int) -> list[tuple[int, list[str], list[str], str]]:
        """(joueur, noms, jeux possibles, état de vérification du fichier) de chaque monde envoyé."""
        found = []
        for key, meta in self.yamls(gid).items():
            try:
                worlds = inspect_yaml(self.yaml_path(gid, key).read_bytes()).worlds
            except (OSError, UploadError):  # fichier disparu ou abîmé : on garde au moins ce qu'on sait
                worlds = [(meta["names"], meta["games"])]
            found += [(meta["owner"], names, games, meta["status"]) for names, games in worlds]
        return found

    def set_yaml_status(self, gid: int, key: str, sha: str, status: str):
        meta = self.yamls(gid).get(key)
        if meta and meta["sha"] == sha:  # remplacé pendant la vérification : le résultat ne vaut plus
            meta["status"] = status
            self.store.save()

    def remove_yaml(self, gid: int, key: str):
        if self.yamls(gid).pop(key, None):
            self.yaml_path(gid, key).unlink(missing_ok=True)
            self.store.save()

    # --- APWORLD ------------------------------------------------------

    def apworlds(self, gid: int) -> dict[str, dict]:
        return self.store.uploads(gid, "apworlds")

    def apworld_path(self, gid: int, name: str) -> Path:
        return self._dir(gid, "apworld") / f"{name}.apworld"

    def apworld_paths(self, gid: int) -> list[Path]:
        return [self.apworld_path(gid, n) for n in sorted(self.apworlds(gid))]

    def add_apworld(self, gid: int, uid: int, filename: str, data: bytes, admin: bool = False) -> tuple[str, dict]:
        """Enregistre un APWORLD, utilisé dès la génération suivante.

        Seul celui qui l'a envoyé (ou un admin) peut le remplacer."""
        name = apworld_name(filename)
        game = inspect_apworld(name, data)
        old = self.apworlds(gid).get(name)
        if old and old["owner"] != uid and not admin:
            raise UploadError(f"`{name}.apworld` a déjà été envoyé par <@{old['owner']}> : "
                              "seul son auteur ou un admin peut le remplacer.")
        self.apworld_path(gid, name).write_bytes(data)
        meta = {"owner": old["owner"] if old else uid, "game": game, "sha": digest(data), "size": len(data),
                "time": time.time()}
        self.apworlds(gid)[name] = meta
        self.store.save()
        return name, meta

    def remove_apworld(self, gid: int, name: str) -> Optional[dict]:
        meta = self.apworlds(gid).pop(name, None)
        if meta:
            self.apworld_path(gid, name).unlink(missing_ok=True)
            # les résultats qui dépendaient de ce fichier ne valent plus
            for yaml_meta in self.yamls(gid).values():
                if not meta["game"] or meta["game"] in yaml_meta["games"]:
                    yaml_meta["status"] = "unchecked"
            self.store.save()
        return meta

    def reset(self, gid: int):
        shutil.rmtree(self.root / str(int(gid)), ignore_errors=True)
