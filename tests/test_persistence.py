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
