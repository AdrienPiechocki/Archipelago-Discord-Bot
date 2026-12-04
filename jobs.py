"""Côté bot : confie une génération au conteneur `generator` (worker.py) via un dossier partagé.

<racine>/in/<job>/   écrit par le bot (monté en lecture seule chez le worker) : job.json, players/, apworlds/
<racine>/out/<job>/  écrit par le worker : result.json et éventuellement output.zip

Le contenu de out/ vient d'un conteneur qui exécute du code envoyé par les joueurs : on s'en méfie
(pas de lien symbolique suivi, taille bornée, types vérifiés).
"""
import asyncio
import json
import os
import shutil
import stat
import time
import uuid
from dataclasses import dataclass, field
from pathlib import Path
from typing import Optional

MAX_RESULT_SIZE = 1024 * 1024
MAX_OUTPUT_SIZE = 200 * 1024 * 1024
HEARTBEAT_MAX_AGE = 30


class JobError(Exception):
    """La génération n'a pas pu être exécutée (≠ génération qui échoue)."""


@dataclass
class Result:
    ok: bool
    error: str = ""
    log: str = ""
    failed_worlds: list[str] = field(default_factory=list)
    output_name: str = ""
    output: Optional[bytes] = None


def read_untrusted(directory: Path, name: str, limit: int) -> Optional[bytes]:
    """Lit un fichier écrit par le worker ; None s'il n'existe pas."""
    try:
        dir_fd = os.open(directory, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
        try:
            fd = os.open(name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=dir_fd)
        finally:
            os.close(dir_fd)
    except FileNotFoundError:
        return None
    except OSError as e:
        raise JobError(f"Réponse invalide du générateur ({e.strerror}).")
    with os.fdopen(fd, "rb") as f:
        if not stat.S_ISREG(os.fstat(fd).st_mode):
            raise JobError("Réponse invalide du générateur (pas un fichier).")
        data = f.read(limit + 1)
    if len(data) > limit:
        raise JobError(f"Fichier produit trop gros (plus de {limit // 1024 // 1024} Mo).")
    return data


def parse_result(raw: bytes) -> Result:
    try:
        data = json.loads(raw)
        return Result(ok=data["ok"] is True, error=str(data.get("error", "")), log=str(data.get("log", "")),
                      failed_worlds=[str(w) for w in data.get("failed_worlds", [])])
    except (ValueError, KeyError, TypeError, AttributeError, RecursionError):
        raise JobError("Réponse illisible du générateur.")


class JobRunner:
    def __init__(self, root: Optional[str], max_wait: float = 1800, poll: float = 1.0):
        self.root = Path(root) if root else None
        self.max_wait = max_wait
        self.poll = poll

    @property
    def configured(self) -> bool:
        return self.root is not None

    def clear(self):
        """Au démarrage du bot : plus personne n'attend les anciennes demandes."""
        if not self.root:
            return
        for sub in ("in", "out"):
            if (self.root / sub).is_dir():
                for entry in (self.root / sub).iterdir():
                    if entry.name != "heartbeat":
                        remove(entry)

    def worker_alive(self) -> bool:
        try:
            return time.time() - os.lstat(self.root / "out" / "heartbeat").st_mtime < HEARTBEAT_MAX_AGE
        except OSError:
            return False

    async def run(self, yamls: list[Path], apworlds: list[Path], full: bool) -> Result:
        """full : génère réellement la partie (zip) ; sinon vérifie seulement que le remplissage réussit."""
        if not self.configured:
            raise JobError("La génération n'est pas configurée sur ce bot (variable `JOBS_DIR`).")
        if not self.worker_alive():
            raise JobError("Le conteneur de génération ne répond pas (`docker compose logs generator`).")
        job = uuid.uuid4().hex
        tmp = self.root / "in" / f".tmp-{job}"
        request, answer = self.root / "in" / job, self.root / "out" / job
        try:
            for sub, files in (("players", yamls), ("apworlds", apworlds)):
                (tmp / sub).mkdir(parents=True)
                for path in files:
                    shutil.copyfile(path, tmp / sub / path.name)
            (tmp / "job.json").write_text(json.dumps({"full": full}))
            tmp.rename(request)  # le worker ne voit la demande qu'une fois complète
            deadline = time.monotonic() + self.max_wait
            while time.monotonic() < deadline:
                raw = read_untrusted(answer, "result.json", MAX_RESULT_SIZE)
                if raw is not None:
                    result = parse_result(raw)
                    if full and result.ok:
                        result.output = read_untrusted(answer, "output.zip", MAX_OUTPUT_SIZE)
                        if result.output is None:
                            raise JobError("Le générateur n'a produit aucun zip.")
                    return result
                if not self.worker_alive():
                    raise JobError("Le conteneur de génération s'est arrêté pendant le travail.")
                await asyncio.sleep(self.poll)
            raise JobError("Délai dépassé : trop de générations en attente ?")
        finally:
            for path in (tmp, request, answer):
                remove(path)


def remove(path: Path):
    """Supprime sans jamais suivre un lien symbolique."""
    if path.is_symlink() or path.is_file():
        path.unlink(missing_ok=True)
    elif path.is_dir():
        shutil.rmtree(path, ignore_errors=True)
