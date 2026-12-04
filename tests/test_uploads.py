import io
import zipfile

import pytest

from storage import Store
from uploads import Library, UploadError, inspect_yaml

YAML = b"name: Alice\ngame: APQuest\n"


def apworld(name="quest", game="My Quest", extra=""):
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as z:
        z.writestr(f"{name}/__init__.py", extra)
        z.writestr(f"{name}/archipelago.json", f'{{"game": "{game}"}}')
    return buf.getvalue()


@pytest.fixture
def lib(tmp_path):
    return Library(Store(str(tmp_path / "data.json")), tmp_path / "uploads")


def test_inspect_yaml_weighted_and_multiple_documents():
    info = inspect_yaml(b"name: A\ngame: {X: 50, Y: 0}\n---\nname: B\ngame: Z\n")
    assert info.names == ["A", "B"] and info.games == ["X", "Z"]


@pytest.mark.parametrize("data", [b"", b"just text", b"game: X\n", b"name: [", b"\xff\xfe\xfa"])
def test_inspect_yaml_rejects(data):
    with pytest.raises(UploadError):
        inspect_yaml(data)


def test_add_yaml_replaces_and_rejects_taken_name(lib):
    key = lib.add_yaml(1, 10, "meta.yaml", YAML)
    assert key == "10_meta.yaml"
    assert lib.add_yaml(1, 10, "meta.yaml", YAML) == key and len(lib.yamls(1)) == 1
    with pytest.raises(UploadError, match="déjà pris"):
        lib.add_yaml(1, 11, "other.yaml", YAML)
    with pytest.raises(UploadError):
        lib.add_yaml(1, 11, "other.txt", YAML)
    lib.remove_yaml(1, key)
    assert not lib.yaml_path(1, key).exists()


def test_stale_status_is_ignored(lib):
    key = lib.add_yaml(1, 10, "a.yaml", YAML)
    lib.set_yaml_status(1, key, "old", "ok")
    assert lib.yamls(1)[key]["status"] == "unchecked"


@pytest.mark.parametrize("filename", ["../x.apworld", "x (1).apworld", "x.zip", ".apworld"])
def test_apworld_filename_rejected(lib, filename):
    with pytest.raises(UploadError):
        lib.add_apworld(1, 10, filename, apworld())


def test_apworld_needs_matching_folder(lib):
    with pytest.raises(UploadError):
        lib.add_apworld(1, 10, "other.apworld", apworld("quest"))
    with pytest.raises(UploadError):
        lib.add_apworld(1, 10, "quest.apworld", b"not a zip")


def test_apworld_unused_until_approved_version_matches(lib):
    _, first = lib.add_apworld(1, 10, "quest.apworld", apworld())
    old_sha = first["sha"][:12]
    assert lib.approved_paths(1) == []
    with pytest.raises(UploadError):
        lib.add_apworld(1, 11, "quest.apworld", apworld(extra="x = 1"))  # attente d'un autre joueur
    _, second = lib.add_apworld(1, 10, "quest.apworld", apworld(extra="x = 2"))
    for sha in (old_sha, ""):  # fichier remplacé après le choix de l'admin
        with pytest.raises(UploadError):
            lib.approve(1, "quest", sha)
    lib.approve(1, "quest", second["sha"][:12])
    assert [p.name for p in lib.approved_paths(1)] == ["quest.apworld"]
    assert second["game"] == "My Quest" and lib.apworlds(1, "pending") == {}
    lib.reset(1)
    assert not (lib.root / "1").exists()
