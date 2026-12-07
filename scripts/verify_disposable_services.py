"""Run against services this script owns; never accept an existing server URL."""
import argparse
import hashlib
import json
import os
from pathlib import Path
import shutil
import socket
import subprocess
import sys
import tempfile
import time
import uuid

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))


def free_port():
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return sock.getsockname()[1]


def wait_ready(process, probe):
    deadline = time.monotonic() + 15
    while time.monotonic() < deadline:
        if process.poll() is not None:
            raise RuntimeError(f"Disposable server exited with {process.returncode}")
        try:
            if probe():
                return
        except Exception:
            pass
        time.sleep(0.1)
    raise RuntimeError("Disposable server readiness not established")


def stop(process):
    if process.poll() is None:
        process.terminate()
        try:
            process.wait(10)
        except subprocess.TimeoutExpired:
            process.kill()
            process.wait(5)


def verify_redis(binary, root, key_count):
    import redis
    from backup_tool.redis_manager import RedisBackupManager
    port = free_port()
    url = f"redis://127.0.0.1:{port}/1"
    with (root / "redis.log").open("wb") as log:
        proc = subprocess.Popen([binary, "--bind", "127.0.0.1", "--port", str(port),
            "--protected-mode", "yes", "--daemonize", "no", "--save", "",
            "--appendonly", "no", "--dir", str(root)], stdout=log, stderr=log)
        mgr = RedisBackupManager(url)
        stage = redis.Redis.from_url(f"redis://127.0.0.1:{port}/2")
        try:
            wait_ready(proc, lambda: mgr.client.info("server")["process_id"] == proc.pid)
            assert mgr.client.dbsize() == stage.dbsize() == 0
            payload = os.urandom(16384)
            with mgr.client.pipeline(transaction=False) as pipe:
                for i in range(key_count):
                    pipe.set(f"bulk:{i}", payload)
                pipe.set(b"\xff:binary", b"\x00\xff")
                pipe.set("ttl", b"v", px=120000)
                pipe.hset("hash", mapping={b"k":b"v"})
                pipe.rpush("list", b"x", b"y")
                pipe.sadd("set", b"a", b"b")
                pipe.zadd("zset", {b"a": 1.5})
                pipe.execute()
            start = time.perf_counter()
            count = mgr.backup("*", str(root))
            backup_seconds = time.perf_counter()-start
            assert count == key_count + 6
            path = root / mgr._pattern_to_filename("*")
            digest = hashlib.sha256(path.read_bytes()).hexdigest()
            # Kill a separate backup writer abruptly after producing its first
            # record. The published previous backup must survive byte-for-byte.
            code = '''
import os,sys
from backup_tool.redis_manager import RedisBackupManager
class Interrupted(RedisBackupManager):
 def _scan_keys(self, pattern):
  yield b"bulk:0"
  os._exit(73)
Interrupted(sys.argv[1]).backup("*", sys.argv[2])
'''
            child = subprocess.run([sys.executable, "-c", code, url, str(root)],
                                   cwd=Path(__file__).resolve().parents[1], check=False, timeout=15)
            assert child.returncode == 73
            assert hashlib.sha256(path.read_bytes()).hexdigest() == digest
            # Full restore preserves old live data in the reserved staging DB.
            mgr.client.set("old-live", b"preserve")
            mgr.client.delete(b"\xff:binary")
            start = time.perf_counter()
            restored = mgr.restore_atomic_full(str(root), 2)
            restore_seconds = time.perf_counter()-start
            assert restored == count
            assert mgr.client.get(b"\xff:binary") == b"\x00\xff"
            assert mgr.client.get("bulk:0") == payload
            assert mgr.client.hgetall("hash") == {b"k": b"v"}
            assert mgr.client.lrange("list", 0, -1) == [b"x", b"y"]
            assert mgr.client.smembers("set") == {b"a", b"b"}
            assert mgr.client.zscore("zset", "a") == 1.5
            assert 0 < mgr.client.pttl("ttl") < 120000
            assert not mgr.client.exists("old-live") and stage.get("old-live") == b"preserve"
            assert not stage.exists(b"\xff:binary")
            # A second swap must refuse the now nonempty reserved database.
            try:
                mgr.restore_atomic_full(str(root), 2)
            except ValueError:
                pass
            else:
                raise AssertionError("Nonempty staging database accepted")
            return {"redis_version":mgr.client.info("server")["redis_version"],
                    "redis_py": redis.__version__, "keys": count, "archive_bytes":path.stat().st_size,
                    "backup_seconds":round(backup_seconds,4), "restore_swap_seconds":round(restore_seconds,4),
                    "crash_preserved_archive":True, "old_database_preserved":True, "binary_and_ttl":True}
        finally:
            mgr.client.close()
            stage.close()
            stop(proc)


def verify_mongo(binary, root):
    from pymongo import MongoClient
    from bson import Binary
    from backup_tool.mongo_manager import MongoBackupManager
    if not shutil.which("mongodump") or not shutil.which("mongorestore"):
        raise RuntimeError("Both MongoDB Database Tools must be on PATH")
    port = free_port()
    dbpath = root / "db"
    dbpath.mkdir()
    url = f"mongodb://127.0.0.1:{port}/?directConnection=true"
    with (root / "mongo.log").open("wb") as log:
        proc = subprocess.Popen([binary, "--bind_ip", "127.0.0.1", "--port", str(port),
                                 "--dbpath", str(dbpath)], stdout=log, stderr=log)
        client = MongoClient(url, serverSelectionTimeoutMS=500, connectTimeoutMS=500)
        try:
            wait_ready(proc, lambda: client.admin.command("serverStatus")["pid"] == proc.pid)
            source = "audit_" + uuid.uuid4().hex[:12]
            stage = source + "_stage"
            mgr = MongoBackupManager(url)
            payload = Binary(os.urandom(8192), subtype=128)
            client[source].records.insert_many({"_id":i, "blob":payload, "tag":"fixture"} for i in range(1000))
            client[source].records.create_index("tag", name="tag_idx")
            start=time.perf_counter()
            mgr.backup(source, str(root))
            backup_seconds=time.perf_counter()-start
            archive=root/mgr._archive_name(source)
            start=time.perf_counter()
            mgr.restore(source, str(root), target_db=stage)
            restore_seconds=time.perf_counter()-start
            assert client[stage].records.count_documents({}) == 1000
            assert client[stage].records.find_one({"_id":42})["blob"] == payload
            assert "tag_idx" in client[stage].records.index_information()
            assert client[source].records.count_documents({}) == 1000
            try:
                mgr.restore(source, str(root), target_db=stage)
            except ValueError:
                pass
            else:
                raise AssertionError("Nonempty staging database accepted")
            mgr.clear(stage)
            assert stage not in client.list_database_names()
            assert client[source].records.count_documents({}) == 1000
            return {"mongo_version":client.server_info()["version"], "documents":1000,
                    "archive_bytes":archive.stat().st_size, "backup_seconds":round(backup_seconds,4),
                    "staged_restore_seconds":round(restore_seconds,4), "original_intact":True,"index_restored":True}
        finally:
            client.close()
            stop(proc)


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    group=parser.add_mutually_exclusive_group(required=True)
    group.add_argument("--redis-server")
    group.add_argument("--mongod")
    parser.add_argument("--work-dir",type=Path)
    parser.add_argument("--redis-keys",type=int,default=1000)
    args=parser.parse_args()
    if not 1<=args.redis_keys<=10000:
        parser.error("--redis-keys must be between 1 and 10000")
    with tempfile.TemporaryDirectory(prefix="backup-audit-",dir=args.work_dir) as directory:
        root=Path(directory)
        result=verify_redis(args.redis_server,root,args.redis_keys) if args.redis_server else verify_mongo(args.mongod,root)
        print(json.dumps(result,indent=2,sort_keys=True))

if __name__=="__main__":
    main()
