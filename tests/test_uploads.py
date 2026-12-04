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


def test_apworld_replaced_only_by_owner_or_admin(lib):
    lib.add_apworld(1, 10, "quest.apworld", apworld())
    assert [p.name for p in lib.apworld_paths(1)] == ["quest.apworld"]
    with pytest.raises(UploadError):
        lib.add_apworld(1, 11, "quest.apworld", apworld(extra="x = 1"))
    lib.add_apworld(1, 10, "quest.apworld", apworld(extra="x = 2"))
    _, meta = lib.add_apworld(1, 99, "quest.apworld", apworld(extra="x = 3"), admin=True)
    assert meta["owner"] == 10 and meta["game"] == "My Quest"
    lib.reset(1)
    assert not (lib.root / "1").exists()


def test_migrates_approval_era_apworlds(tmp_path):
    store = Store(str(tmp_path / "data.json"))
    root = tmp_path / "uploads"
    for state, name, owner in (("approved", "a", 10), ("pending", "b", 11), ("pending", "a", 12)):
        store.uploads(1, f"apworlds_{state}")[name] = {"owner": owner, "game": name, "sha": "", "size": 1}
        (root / "1" / state).mkdir(parents=True, exist_ok=True)
        (root / "1" / state / f"{name}.apworld").write_text(state)
    store.uploads(1, "yamls")["k"] = {"status": "waiting"}
    lib = Library(store, root)
    assert {n: m["owner"] for n, m in lib.apworlds(1).items()} == {"a": 10, "b": 11}
    assert lib.apworld_path(1, "a").read_text() == "approved"
    assert lib.yamls(1)["k"]["status"] == "unchecked" and "apworlds_pending" not in store.guild(1)
