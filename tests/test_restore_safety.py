import json
from pathlib import Path
from unittest.mock import MagicMock
import pytest
import redis
from backup_tool.redis_manager import RedisBackupManager
from backup_tool.mongo_manager import MongoBackupManager

def test_restore_uses_validated_snapshot_even_if_original_file_changes(tmp_path, monkeypatch):
    client = MagicMock()
    client.connection_pool.connection_kwargs = {'decode_responses': False}
    monkeypatch.setattr(redis.Redis, "from_url", lambda *a, **kw: client)
    mgr = RedisBackupManager("redis://localhost")
    client.scan.return_value = (0, [b"one", b"two"])
    pipe = client.pipeline.return_value.__enter__.return_value
    pipe.dump.return_value = pipe
    pipe.pttl.return_value = pipe
    pipe.time.return_value = pipe
    pipe.execute.side_effect = [(b"a", -1, (100, 0)), (b"b", -1, (100, 0))]
    mgr.backup("*", str(tmp_path))
    path = tmp_path / mgr._pattern_to_filename("*")
    def modify(*args, **kwargs):
        path.write_bytes(b"corrupted after first restore")
    client.restore.side_effect = modify
    assert mgr.restore("*", str(tmp_path)) == 2
    assert client.restore.call_count == 2

def test_mongo_restore_refuses_symlink(tmp_path, monkeypatch):
    mgr = MongoBackupManager("mongodb://example")
    source = tmp_path / "other.archive"
    source.write_bytes(b"archive")
    archive = tmp_path / mgr._archive_name("myapp")
    try:
        archive.symlink_to(source)
    except OSError:
        pytest.skip("symlink permission unavailable")
    run = MagicMock()
    monkeypatch.setattr(mgr, "_run", run)
    with pytest.raises((ValueError, FileNotFoundError)):
        mgr.restore("myapp", str(tmp_path))
    run.assert_not_called()

def test_mongo_restore_stops_on_server_errors(tmp_path, monkeypatch):
    mgr = MongoBackupManager("mongodb://example")
    (tmp_path / mgr._archive_name("myapp")).write_bytes(b"archive")
    run = MagicMock()
    monkeypatch.setattr(mgr, "_run", run)
    mgr.restore("myapp", str(tmp_path))
    assert "--stopOnError" in run.call_args.args[0]
