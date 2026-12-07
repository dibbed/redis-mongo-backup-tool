import os
from pathlib import Path
from unittest.mock import MagicMock
import pytest
import redis
from backup_tool.redis_manager import RedisBackupManager
from backup_tool.mongo_manager import MongoBackupManager

def test_atomic_redis_refuses_nonempty_staging(monkeypatch, tmp_path):
    live, stage = MagicMock(), MagicMock()
    live.connection_pool.connection_kwargs = {"decode_responses": False, "db": 1}
    stage.connection_pool.connection_kwargs = {"decode_responses": False, "db": 2}
    live.info.side_effect = lambda section: {"cluster_enabled": 0} if section == "cluster" else {"role": "master", "run_id": "test-server"}
    stage.info.return_value = {"run_id": "test-server"}
    stage.dbsize.return_value = 1
    monkeypatch.setattr(redis.Redis, "from_url", MagicMock(side_effect=[live,stage]))
    mgr = RedisBackupManager("redis://localhost/1")
    with pytest.raises(ValueError, match="empty"):
        mgr.restore_atomic_full(str(tmp_path), 2)
    live.connection_pool.get_connection.assert_not_called()
    stage.restore.assert_not_called()

def test_atomic_redis_never_swaps_on_restore_failure(monkeypatch, tmp_path):
    live, stage = MagicMock(), MagicMock()
    live.connection_pool.connection_kwargs = {"decode_responses": False, "db": 1}
    stage.connection_pool.connection_kwargs = {"decode_responses": False, "db": 2}
    live.info.side_effect = lambda section: {"cluster_enabled": 0} if section == "cluster" else {"role": "master", "run_id": "test-server"}
    stage.info.return_value = {"run_id": "test-server"}
    stage.dbsize.return_value = 0
    monkeypatch.setattr(redis.Redis, "from_url", MagicMock(side_effect=[live,stage]))
    mgr = RedisBackupManager("redis://localhost/1")
    with pytest.raises(FileNotFoundError):
        mgr.restore_atomic_full(str(tmp_path), 2)
    live.connection_pool.get_connection.assert_not_called()

def test_mongo_staged_restore_is_non_destructive(monkeypatch, tmp_path):
    mgr = MongoBackupManager("mongodb://example")
    (tmp_path / mgr._archive_name("myapp")).write_bytes(b"archive")
    run = MagicMock()
    monkeypatch.setattr(mgr, "_run", run)
    client = MagicMock()
    client.__enter__.return_value.__getitem__.return_value.list_collection_names.return_value = []
    monkeypatch.setattr("backup_tool.mongo_manager.MongoClient", lambda *a, **k: client)
    mgr.restore("myapp", str(tmp_path), target_db="myapp_stage")
    command = run.call_args.args[0]
    assert "--drop" not in command
    assert command[command.index("--nsFrom")+1] == "myapp.*"
    assert command[command.index("--nsTo")+1] == "myapp_stage.*"
    assert "--stopOnError" in command
    client.__enter__.return_value.__getitem__.return_value.list_collection_names.return_value = ["existing"]
    with pytest.raises(ValueError, match="empty"):
        mgr.restore("myapp", str(tmp_path), target_db="myapp_stage")
    assert run.call_count == 1

def test_encrypted_archive_roundtrip_and_tamper_no_publication(tmp_path):
    from backup_tool.archive_crypto import generate_key, encrypt_file, decrypt_file
    key = tmp_path / "key"
    generate_key(key)
    assert len(key.read_bytes()) == 32
    with pytest.raises(FileExistsError):
        generate_key(key)
    src, encrypted, restored = (tmp_path / x for x in ("src", "enc", "restored"))
    src.write_bytes(os.urandom(2 * 1024 * 1024 + 19))
    encrypt_file(src, encrypted, key)
    assert encrypted.read_bytes() != src.read_bytes()
    decrypt_file(encrypted, restored, key)
    assert restored.read_bytes() == src.read_bytes()
    with pytest.raises(FileExistsError):
        decrypt_file(encrypted, restored, key)
    ciphertext = bytearray(encrypted.read_bytes())
    ciphertext[-1] ^= 1
    encrypted.write_bytes(ciphertext)
    with pytest.raises(ValueError):
        decrypt_file(encrypted, tmp_path / "bad", key)
    assert not (tmp_path / "bad").exists()
    assert not list(tmp_path.glob(".archive-*.tmp"))

def test_swap_ack_loss_never_retries(monkeypatch, tmp_path):
    live, stage = MagicMock(), MagicMock()
    live.connection_pool.connection_kwargs = {"decode_responses": False, "db": 1}
    stage.connection_pool.connection_kwargs = {"decode_responses": False, "db": 2}
    live.info.side_effect = lambda section: {"cluster_enabled": 0} if section == "cluster" else {"role": "master", "run_id": "same"}
    stage.info.return_value = {"run_id": "same"}
    stage.dbsize.side_effect = [0, 1]
    monkeypatch.setattr(redis.Redis, "from_url", MagicMock(side_effect=[live, stage]))
    monkeypatch.setattr(RedisBackupManager, "restore", lambda *a, **k: 1)
    conn = live.connection_pool.get_connection.return_value
    conn.read_response.side_effect = redis.ConnectionError("lost ack")
    with pytest.raises(RuntimeError, match="uncertain"):
        RedisBackupManager("redis://localhost/1").restore_atomic_full(str(tmp_path), 2)
    conn.send_command.assert_called_once_with("SWAPDB", 1, 2)
    conn.disconnect.assert_called_once()
    live.connection_pool.release.assert_called_once_with(conn)
