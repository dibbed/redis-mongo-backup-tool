import json
import os
import subprocess
import time
import uuid
from pathlib import Path
from unittest.mock import MagicMock

import pytest
import redis

from backup_tool.redis_manager import RedisBackupManager
from backup_tool.mongo_manager import MongoBackupManager


@pytest.fixture
def manager(monkeypatch):
    client = MagicMock()
    client.connection_pool.connection_kwargs = {"decode_responses": False}
    monkeypatch.setattr(redis.Redis, "from_url", lambda *a, **kw: client)
    mgr = RedisBackupManager("redis://localhost")
    client.scan.return_value = (0, [b"\xff:key", b"key"])
    pipe = client.pipeline.return_value.__enter__.return_value
    pipe.dump.return_value = pipe
    pipe.pttl.return_value = pipe
    pipe.time.return_value = pipe
    pipe.execute.side_effect = [(b"\x00\xff", -1, (100, 0)), (b"payload", 1000, (100, 0))]
    client.time.return_value = (100, 0)
    return mgr, client, pipe


def test_binary_and_absolute_ttl_roundtrip(manager, tmp_path):
    mgr, client, _ = manager
    assert mgr.backup("*", str(tmp_path)) == 2
    assert mgr.restore("*", str(tmp_path)) == 2
    client.restore.assert_any_call(b"\xff:key", 0, b"\x00\xff", replace=True, absttl=False)
    client.restore.assert_any_call(b"key", 101000, b"payload", replace=True, absttl=True)


def test_failed_backup_preserves_previous_file(manager, tmp_path):
    mgr, _, pipe = manager
    mgr.backup("*", str(tmp_path))
    path = tmp_path / mgr._pattern_to_filename("*")
    old = path.read_bytes()
    pipe.execute.side_effect = RuntimeError("interrupted")
    with pytest.raises(RuntimeError):
        mgr.backup("*", str(tmp_path))
    assert path.read_bytes() == old
    assert list(tmp_path.iterdir()) == [path]


def test_corrupt_backup_does_not_restore_any_key(manager, tmp_path):
    mgr, client, _ = manager
    mgr.backup("*", str(tmp_path))
    path = tmp_path / mgr._pattern_to_filename("*")
    path.write_bytes(path.read_bytes().replace(b"payload", b"other")[:-10])
    with pytest.raises(ValueError):
        mgr.restore("*", str(tmp_path))
    client.restore.assert_not_called()


def test_expired_records_are_skipped(manager, tmp_path):
    mgr, client, _ = manager
    mgr.backup("*", str(tmp_path))
    client.time.return_value = (102, 0)
    assert mgr.restore("*", str(tmp_path)) == 1
    assert client.restore.call_count == 1


def test_scan_batches_and_filename_collision(manager):
    mgr, client, pipe = manager
    pipe.execute.side_effect = [[1]*200, [1]*200, [1]*1]
    assert mgr.clear_keys(str(i) for i in range(401)) == 401
    assert pipe.execute.call_count == 3
    assert mgr._pattern_to_filename("a:*") != mgr._pattern_to_filename("a/?")
    assert "/" not in mgr._pattern_to_filename("../*")


def test_legacy_requires_opt_in_and_keeps_relative_ttl(manager, tmp_path):
    mgr, client, _ = manager
    path = tmp_path / mgr._legacy_filename("abc:*")
    path.write_text(json.dumps({"abc:x": {"value":"eA==", "ttl":123}}))
    with pytest.raises(FileNotFoundError):
        mgr.restore("abc:*", str(tmp_path))
    assert mgr.restore("abc:*", str(tmp_path), legacy=True) == 1
    client.restore.assert_called_once_with("abc:x",123,b"x",replace=True)


def test_mongo_staging_preserves_previous_archive(monkeypatch, tmp_path):
    mgr = MongoBackupManager("mongodb://example")
    def dump(command):
        path = Path(next(x.split("=",1)[1] for x in command if x.startswith("--archive=")))
        path.write_bytes(b"archive")
    monkeypatch.setattr(mgr, "_run", dump)
    mgr.backup("myapp", str(tmp_path))
    archive = tmp_path / mgr._archive_name("myapp")
    assert archive.read_bytes() == b"archive"
    def fail(command):
        dump(command)
        raise RuntimeError("failure")
    monkeypatch.setattr(mgr, "_run", fail)
    with pytest.raises(RuntimeError):
        mgr.backup("myapp", str(tmp_path))
    assert archive.read_bytes() == b"archive"
    assert list(tmp_path.iterdir()) == [archive]


def test_mongo_restore_uses_exact_namespace_and_existing_archive(monkeypatch, tmp_path):
    mgr = MongoBackupManager("mongodb://example")
    run = MagicMock()
    monkeypatch.setattr(mgr, "_run", run)
    with pytest.raises(FileNotFoundError):
        mgr.restore("myapp", str(tmp_path))
    run.assert_not_called()
    archive = tmp_path / mgr._archive_name("myapp")
    archive.write_bytes(b"archive")
    mgr.restore("myapp", str(tmp_path))
    cmd = run.call_args.args[0]
    assert cmd[0] == "mongorestore" and "myapp.*" in cmd and "--drop" in cmd


@pytest.mark.parametrize("name", ["../outside", "admin", "local", "config", "name.*", ""])
def test_mongo_rejects_unsafe_names(name, tmp_path):
    mgr = MongoBackupManager("mongodb://example")
    with pytest.raises(ValueError):
        mgr.backup(name, str(tmp_path))
    with pytest.raises(ValueError):
        mgr.restore(name, str(tmp_path))
    with pytest.raises(ValueError):
        mgr.clear(name)


def test_subprocess_failure_does_not_expose_uri(monkeypatch):
    def fail(command, **kw):
        raise subprocess.CalledProcessError(1, command)
    monkeypatch.setattr(subprocess, "run", fail)
    with pytest.raises(RuntimeError, match="mongodump failed") as error:
        MongoBackupManager._run(["mongodump","--uri","mongodb://secret"])
    assert "secret" not in str(error.value)


@pytest.mark.skipif(not os.getenv("TEST_REDIS_URL"), reason="requires explicitly configured disposable Redis")
def test_real_redis_binary_roundtrip(tmp_path):
    mgr = RedisBackupManager(os.environ["TEST_REDIS_URL"])
    prefix = "backup-test-" + uuid.uuid4().hex + ":"
    key = prefix.encode() + b"\xff"
    ttl_key = prefix.encode() + b"ttl"
    try:
        mgr.client.set(key, b"\x00\xff")
        mgr.client.set(ttl_key, b"value", px=20000)
        assert mgr.backup(prefix + "*", str(tmp_path)) == 2
        before = mgr.client.pttl(ttl_key)
        assert mgr.clear_by_pattern(prefix + "*") == 2
        assert mgr.restore(prefix + "*", str(tmp_path)) == 2
        assert mgr.client.get(key) == b"\x00\xff"
        assert mgr.client.get(ttl_key) == b"value"
        assert 0 < mgr.client.pttl(ttl_key) <= before + 50
    finally:
        mgr.client.delete(key, ttl_key)
