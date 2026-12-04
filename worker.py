"""Conteneur de génération : exécute Archipelago sur les demandes déposées par le bot (voir jobs.py).

Il exécute le code des APWORLD : il tourne sans réseau, sans token Discord et sans data.json.
N'utilise que la bibliothèque standard.
"""
import json
import logging
import os
import re
import shutil
import signal
import subprocess
import sys
import tempfile
import threading
import time
from pathlib import Path

log = logging.getLogger("worker")

JOBS = Path(os.getenv("JOBS_DIR", "/jobs"))
ARCHIPELAGO = Path(os.getenv("ARCHIPELAGO_DIR", "/opt/Archipelago"))
ROMS = Path(os.getenv("ROMS_DIR", "/roms"))
TIMEOUT = int(os.getenv("GEN_TIMEOUT", "600"))
LOG_TAIL = 200_000


def heartbeat():
    while True:
        try:
            (JOBS / "out" / "heartbeat").touch()
        except OSError:
            log.exception("heartbeat")
        time.sleep(5)


def error_summary(output: str) -> str:
    """Le message de la dernière exception, sans la pile d'appels."""
    lines = output.rstrip().splitlines()
    starts = [i for i, line in enumerate(lines) if line.startswith("Traceback (most recent call last)")]
    if starts:
        for i in range(starts[-1] + 1, len(lines)):
            if lines[i] and not lines[i].startswith((" ", "\t")):
                lines = lines[i:]
                break
    # la confirmation "Press enter to close." de Generate.py échoue faute de clavier : sans intérêt
    text = "\n".join(strip_frames(lines)).split("Exception ignored in atexit callback")[0]
    text = text.replace("Press enter to close.", "").strip()
    return text[:3000] if starts else text[-1500:]


def strip_frames(lines: list[str]) -> list[str]:
    """Retire les piles d'appels imbriquées dans le message (Archipelago y recopie les causes) et les redites."""
    kept, in_frame = [], False
    for line in lines:
        if line.startswith('  File "'):
            in_frame = True
            continue
        if in_frame and line.startswith("    "):
            continue
        in_frame = False
        if line.startswith("Traceback (most recent call last)") or (line.strip() and not line.strip(" ^~")):
            continue
        if not kept or kept[-1] != line:
            kept.append(line)
    return kept


def failed_worlds(output: str) -> list[str]:
    """APWORLD que le générateur n'a pas réussi à charger (la génération continue sans eux)."""
    found = re.findall(r"(?:Could not load world \w+\(|Did not load )(\S+?\.apworld)", output)
    return sorted({Path(p).stem for p in found})


def execute(command: list[str], cwd: Path, env: dict, logfile: Path, timeout: int) -> int | None:
    """Renvoie le code de sortie, ou None si le délai est dépassé."""
    with logfile.open("wb") as out:
        proc = subprocess.Popen(command, cwd=cwd, env=env, stdin=subprocess.DEVNULL, stdout=out,
                                stderr=subprocess.STDOUT, start_new_session=True)
        try:
            return proc.wait(timeout)
        except subprocess.TimeoutExpired:
            return None
        finally:
            try:
                os.killpg(proc.pid, signal.SIGKILL)  # y compris d'éventuels sous-processus laissés par un monde
            except ProcessLookupError:
                pass
            proc.wait()


def generate(request: Path, answer: Path, workdir: Path) -> dict:
    full = json.loads((request / "job.json").read_text())["full"]
    home = workdir / "home"
    # Archipelago étant en lecture seule, il travaille dans $XDG_DATA_HOME/Archipelago : neuf à chaque demande,
    # donc seuls les APWORLD de cette demande sont chargés
    user = home / "share" / "Archipelago"
    shutil.copytree(request / "apworlds", user / "worlds")
    if ROMS.is_dir():
        for rom in ROMS.iterdir():
            if rom.is_file():
                (user / rom.name).symlink_to(rom.resolve())
    shutil.copytree(request / "players", workdir / "players")
    output = workdir / "output"
    output.mkdir()
    env = {"PATH": os.environ.get("PATH", "/usr/bin:/bin"), "LANG": "C.UTF-8", "HOME": str(home),
           "XDG_DATA_HOME": str(home / "share"), "XDG_CACHE_HOME": str(home / "cache"),
           "XDG_CONFIG_HOME": str(home / "config"), "SKIP_REQUIREMENTS_UPDATE": "1",
           "PYTHONUNBUFFERED": "1", "PYTHONDONTWRITEBYTECODE": "1"}
    command = [sys.executable, str(ARCHIPELAGO / "Generate.py"),
               "--player_files_path", str(workdir / "players"), "--outputpath", str(output)]
    if not full:
        command.append("--skip_output")  # remplissage seul : plus rapide et sans ROM
    logfile = workdir / "generate.log"
    code = execute(command, workdir, env, logfile, TIMEOUT)
    with logfile.open("rb") as f:
        f.seek(max(0, logfile.stat().st_size - LOG_TAIL))
        text = f.read().decode("utf-8", "replace")
    result = {"ok": code == 0, "log": text, "failed_worlds": failed_worlds(text), "error": ""}
    if code is None:
        result["error"] = f"Génération interrompue après {TIMEOUT} s."
    elif code != 0:
        result["error"] = error_summary(text) or f"Le générateur s'est arrêté (code {code})."
    elif full:
        zips = list(output.glob("*.zip"))
        if zips:
            shutil.copyfile(zips[0], answer / "output.zip")
        else:
            result.update(ok=False, error="La génération s'est terminée sans produire de zip.")
    return result


def process(request: Path):
    answer = JOBS / "out" / request.name
    answer.mkdir(exist_ok=True)
    log.info("Demande %s", request.name)
    try:
        with tempfile.TemporaryDirectory() as tmp:
            result = generate(request, answer, Path(tmp))
    except Exception as e:  # noqa: BLE001 - le bot doit toujours recevoir une réponse
        log.exception("Demande %s", request.name)
        result = {"ok": False, "error": f"Erreur interne du générateur : {e}"}
    tmp_result = answer / "result.tmp"
    tmp_result.write_text(json.dumps(result))
    tmp_result.replace(answer / "result.json")
    log.info("Demande %s terminée (%s)", request.name, "succès" if result["ok"] else "échec")


def pending_requests() -> list[Path]:
    """Demandes sans réponse, la plus ancienne d'abord."""
    found = []
    for path in (JOBS / "in").iterdir():
        if not path.name.startswith(".") and not (JOBS / "out" / path.name / "result.json").exists():
            try:
                found.append((path.stat().st_mtime, path))
            except FileNotFoundError:  # retirée par le bot entre-temps
                pass
    return [path for _, path in sorted(found)]


def main():
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    (JOBS / "out").mkdir(parents=True, exist_ok=True)
    threading.Thread(target=heartbeat, daemon=True).start()
    log.info("En attente de demandes dans %s", JOBS / "in")
    while True:
        try:
            for request in pending_requests()[:1]:
                process(request)
        except OSError:
            log.exception("Dossier des demandes inaccessible")
        time.sleep(1)


if __name__ == "__main__":
    main()
