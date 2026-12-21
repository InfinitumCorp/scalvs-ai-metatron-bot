import json

import pytest

from scalvs_metatron.persistence import OntologyPersistence, OntologyPersistenceError


def test_roundtrip_and_missing(tmp_path):
    p = OntologyPersistence(tmp_path / "o.json")
    assert p.load() == {}
    p.save({"a": 1})
    assert p.load() == {"a": 1}


def test_invalid_utf8_is_persistence_error(tmp_path):
    f = tmp_path / "o.json"
    f.write_bytes(b'{"a": "\xff\xfe"}')
    with pytest.raises(OntologyPersistenceError, match="UTF-8"):
        OntologyPersistence(f).load()


def test_deeply_nested_json_is_persistence_error(tmp_path):
    f = tmp_path / "o.json"
    f.write_text("[" * 200000 + "]" * 200000, encoding="utf-8")
    with pytest.raises(OntologyPersistenceError):
        OntologyPersistence(f).load()


def test_non_object_rejected(tmp_path):
    f = tmp_path / "o.json"
    f.write_text(json.dumps([1]), encoding="utf-8")
    with pytest.raises(OntologyPersistenceError, match="object"):
        OntologyPersistence(f).load()


def test_failed_serialization_keeps_previous_file(tmp_path):
    f = tmp_path / "o.json"
    p = OntologyPersistence(f)
    p.save({"a": 1})
    with pytest.raises(ValueError):
        p.save({"a": float("nan")})
    assert p.load() == {"a": 1}
    assert [x.name for x in tmp_path.iterdir()] == ["o.json"]


def test_failed_replace_cleans_up_temp_and_keeps_previous_file(tmp_path, monkeypatch):
    f = tmp_path / "o.json"
    p = OntologyPersistence(f)
    p.save({"a": 1})

    def boom(src, dst):
        raise PermissionError("replace denied")

    monkeypatch.setattr("scalvs_metatron.persistence.os.replace", boom)
    with pytest.raises(PermissionError):
        p.save({"a": 2})
    monkeypatch.undo()
    assert p.load() == {"a": 1}
    assert [x.name for x in tmp_path.iterdir()] == ["o.json"]


def test_save_creates_missing_parent_directories(tmp_path):
    p = OntologyPersistence(tmp_path / "x" / "y" / "o.json")
    p.save({"k": "v"})
    assert p.load() == {"k": "v"}


def test_save_fsyncs_parent_directory_after_replace(tmp_path, monkeypatch):
    import os
    import sys

    if sys.platform == "win32":
        pytest.skip("directories cannot be opened for fsync on Windows")
    events = []
    real_replace, real_fsync = os.replace, os.fsync
    monkeypatch.setattr("scalvs_metatron.persistence.os.replace", lambda a, b: (events.append("replace"), real_replace(a, b))[1])
    monkeypatch.setattr("scalvs_metatron.persistence.os.fsync", lambda fd: (events.append("fsync"), real_fsync(fd))[1])
    OntologyPersistence(tmp_path / "o.json").save({"a": 1})
    assert events == ["fsync", "replace", "fsync"]


@pytest.mark.parametrize("literal", ["NaN", "Infinity", "-Infinity"])
def test_non_finite_numbers_rejected_on_load(tmp_path, literal):
    path = tmp_path / "o.json"
    path.write_text('{"a": %s}' % literal, encoding="utf-8")
    with pytest.raises(OntologyPersistenceError, match="not valid JSON"):
        OntologyPersistence(path).load()
