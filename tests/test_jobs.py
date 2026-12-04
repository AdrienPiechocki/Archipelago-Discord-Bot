import asyncio
import threading

import pytest

import worker
from jobs import JobError, JobRunner, read_untrusted

# faux Generate.py : échoue si un YAML contient "bad", sinon écrit un zip (sauf --skip_output)
FAKE = '''
import sys, pathlib
args = sys.argv
players = pathlib.Path(args[args.index("--player_files_path") + 1])
if any("bad" in p.read_text() for p in players.iterdir()):
    raise ValueError("fichier invalide")
if "--skip_output" not in args:
    (pathlib.Path(args[args.index("--outputpath") + 1]) / "AP_1.zip").write_bytes(b"ZIP")
'''


@pytest.fixture
def setup(tmp_path, monkeypatch):
    jobs = tmp_path / "jobs"
    (jobs / "in").mkdir(parents=True)
    (jobs / "out").mkdir()
    (jobs / "out" / "heartbeat").touch()
    ap = tmp_path / "ap"
    ap.mkdir()
    (ap / "Generate.py").write_text(FAKE)
    monkeypatch.setattr(worker, "JOBS", jobs)
    monkeypatch.setattr(worker, "ARCHIPELAGO", ap)
    monkeypatch.setattr(worker, "ROMS", tmp_path / "roms")
    stop = threading.Event()

    def loop():
        while not stop.wait(0.02):
            for request in worker.pending_requests()[:1]:
                worker.process(request)

    thread = threading.Thread(target=loop)
    thread.start()
    yield tmp_path, JobRunner(str(jobs), max_wait=20, poll=0.02)
    stop.set()
    thread.join()


def run(runner, tmp_path, content, full):
    player = tmp_path / "p.yaml"
    player.write_text(content)
    return asyncio.run(runner.run([player], [], full))


def test_success_and_output(setup):
    tmp_path, runner = setup
    assert run(runner, tmp_path, "good", False).output is None
    assert run(runner, tmp_path, "good", True).output == b"ZIP"
    assert [p.name for p in (runner.root / "out").iterdir()] == ["heartbeat"]
    assert list((runner.root / "in").iterdir()) == []


def test_failure_reports_error(setup):
    tmp_path, runner = setup
    result = run(runner, tmp_path, "bad", True)
    assert not result.ok and result.error == "ValueError: fichier invalide"


def test_worker_absent(tmp_path):
    with pytest.raises(JobError, match="ne répond pas"):
        asyncio.run(JobRunner(str(tmp_path)).run([], [], False))


def test_untrusted_output_never_follows_symlinks(tmp_path):
    secret = tmp_path / "secret"
    secret.mkdir()
    (secret / "result.json").write_text("token")
    out = tmp_path / "out"
    out.mkdir()
    (out / "result.json").symlink_to(secret / "result.json")
    (tmp_path / "linkdir").symlink_to(secret)
    for directory in (out, tmp_path / "linkdir"):
        with pytest.raises(JobError):
            read_untrusted(directory, "result.json", 100)


def test_error_summary_strips_nested_frames():
    output = ('Traceback (most recent call last):\n  File "g.py", line 1, in <module>\n    main()\n'
              'ValueError: 1 error\n\n1. File a.yaml is invalid.\nException: No world\n    ^^^^\n'
              '  File "g.py", line 2\n    raise Exception\nException: No world\nPress enter to close.')
    assert worker.error_summary(output) == "ValueError: 1 error\n\n1. File a.yaml is invalid.\nException: No world"


def test_failed_worlds():
    output = "Could not load world WorldSource(/tmp/x/worlds/quest.apworld, is_zip=True, relative=False):"
    assert worker.failed_worlds(output) == ["quest"]
