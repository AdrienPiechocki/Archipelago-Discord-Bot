"""Fichiers envoyés par les joueurs : validation et rangement sur disque.

Rien ici n'exécute le contenu d'un APWORLD : on lit seulement l'index du zip et son manifeste.
Les métadonnées sont dans data.json (voir Store), les fichiers dans <racine>/<guilde>/{yaml,pending,approved}/.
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
MAX_YAMLS_PER_USER = 10
MAX_PENDING_PER_USER = 10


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
        if key not in yamls and sum(m["owner"] == uid for m in yamls.values()) >= MAX_YAMLS_PER_USER:
            raise UploadError(f"Tu as déjà {MAX_YAMLS_PER_USER} YAML enregistrés, retires-en avec `/yaml remove`.")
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

    def apworlds(self, gid: int, state: str) -> dict[str, dict]:
        """state : "pending" (en attente de validation) ou "approved"."""
        return self.store.uploads(gid, f"apworlds_{state}")

    def apworld_path(self, gid: int, state: str, name: str) -> Path:
        return self._dir(gid, state) / f"{name}.apworld"

    def approved_paths(self, gid: int) -> list[Path]:
        return [self.apworld_path(gid, "approved", n) for n in sorted(self.apworlds(gid, "approved"))]

    def add_apworld(self, gid: int, uid: int, filename: str, data: bytes) -> tuple[str, dict]:
        """Met un APWORLD en attente ; il n'est jamais utilisé avant `approve`."""
        name = apworld_name(filename)
        game = inspect_apworld(name, data)
        sha = digest(data)
        if self.apworlds(gid, "approved").get(name, {}).get("sha") == sha:
            raise UploadError("Cette version exacte est déjà validée.")
        pending = self.apworlds(gid, "pending")
        old = pending.get(name)
        if old and old["owner"] != uid:
            raise UploadError(f"Un `{name}.apworld` envoyé par <@{old['owner']}> attend déjà une validation.")
        if not old and sum(m["owner"] == uid for m in pending.values()) >= MAX_PENDING_PER_USER:
            raise UploadError("Tu as trop d'APWORLD en attente de validation.")
        self.apworld_path(gid, "pending", name).write_bytes(data)
        pending[name] = {"owner": uid, "game": game, "sha": sha, "size": len(data), "time": time.time()}
        self.store.save()
        return name, pending[name]

    def approve(self, gid: int, name: str, sha_prefix: str) -> dict:
        """Valide la version dont l'empreinte commence par `sha_prefix` : celle que l'admin a choisie, pas une autre."""
        pending = self.apworlds(gid, "pending")
        meta = pending.get(name)
        if not meta:
            raise UploadError("Aucun APWORLD de ce nom en attente.")
        source = self.apworld_path(gid, "pending", name)
        if len(sha_prefix) < 12 or not meta["sha"].startswith(sha_prefix) or digest(source.read_bytes()) != meta["sha"]:
            raise UploadError("Le fichier a changé depuis : choisis-le de nouveau dans la liste.")
        source.replace(self.apworld_path(gid, "approved", name))
        self.apworlds(gid, "approved")[name] = pending.pop(name)
        self.store.save()
        return meta

    def remove_apworld(self, gid: int, state: str, name: str) -> Optional[dict]:
        meta = self.apworlds(gid, state).pop(name, None)
        if meta:
            self.apworld_path(gid, state, name).unlink(missing_ok=True)
            # les résultats qui dépendaient de ce fichier ne valent plus
            for yaml_meta in self.yamls(gid).values():
                affected = not meta["game"] or meta["game"] in yaml_meta["games"]
                if affected and (state == "approved" or yaml_meta["status"] == "waiting"):
                    yaml_meta["status"] = "unchecked"
            self.store.save()
        return meta

    def reset(self, gid: int):
        shutil.rmtree(self.root / str(int(gid)), ignore_errors=True)
