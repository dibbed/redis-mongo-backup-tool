import base64
import hashlib
import itertools
import json
import logging
import os
import re
import tempfile
from pathlib import Path
from typing import Iterable

import redis

logger = logging.getLogger(__name__)


def _b64(value: bytes) -> str:
    return base64.b64encode(value).decode("ascii")


def _unb64(value: str) -> bytes:
    if not isinstance(value, str):
        raise ValueError("Invalid base64 field")
    return base64.b64decode(value, validate=True)


def _line(value: dict) -> bytes:
    return (json.dumps(value, separators=(",", ":"), ensure_ascii=True) + "\n").encode("ascii")


class RedisBackupManager:
    """Streaming Redis DUMP/RESTORE backups; binary keys and values are preserved."""

    def __init__(self, redis_url: str, decode_responses: bool = False) -> None:
        if decode_responses:
            raise ValueError("Binary Redis responses are required")
        self.client = redis.Redis.from_url(redis_url, decode_responses=False)
        if self.client.connection_pool.connection_kwargs.get("decode_responses"):
            raise ValueError("Redis URL must not enable decode_responses")

    def _scan_keys(self, pattern: str):
        cursor = 0
        while True:
            cursor, keys = self.client.scan(cursor=cursor, match=pattern, count=200)
            yield from keys
            if cursor == 0:
                break

    @staticmethod
    def _pattern_to_filename(pattern: str) -> str:
        safe = re.sub(r"[^A-Za-z0-9._-]+", "_", pattern).strip("_.")[:40] or "pattern"
        digest = hashlib.sha256(pattern.encode("utf-8")).hexdigest()
        return f"redis-{safe}-{digest}.jsonl"

    @staticmethod
    def _legacy_filename(pattern: str) -> str:
        safe = re.sub(r"[^A-Za-z0-9._-]+", "_", pattern).strip("_") or "pattern"
        if len(safe) > 64:
            safe = f"{safe[:64]}_{hashlib.sha1(pattern.encode()).hexdigest()[:8]}"
        return f"{safe}.json"

    def backup(self, pattern: str, backup_dir: str) -> int:
        """Stream records into a temporary file; publish only a completed backup."""
        directory = Path(backup_dir)
        directory.mkdir(parents=True, exist_ok=True)
        target = directory / self._pattern_to_filename(pattern)
        count = 0
        digest = hashlib.sha256()
        fd, staging = tempfile.mkstemp(prefix=".redis-", suffix=".tmp", dir=directory)
        try:
            with os.fdopen(fd, "wb") as handle:
                handle.write(_line({"version": 2, "pattern": pattern}))
                for key in self._scan_keys(pattern):
                    # Commands execute together so DUMP, remaining TTL and server
                    # clock describe the same key as closely as Redis permits.
                    with self.client.pipeline(transaction=True) as pipe:
                        payload, ttl, (seconds, micros) = pipe.dump(key).pttl(key).time().execute()
                    if payload is None or ttl in (-2, 0):
                        continue
                    if ttl < -1:
                        raise ValueError("Unexpected Redis TTL")
                    expires_at = 0 if ttl == -1 else seconds * 1000 + micros // 1000 + ttl
                    record = _line({"key": _b64(key), "value": _b64(payload), "expires_at_ms": expires_at})
                    handle.write(record)
                    digest.update(record)
                    count += 1
                handle.write(_line({"count": count, "sha256": digest.hexdigest()}))
                handle.flush()
                os.fsync(handle.fileno())
            os.replace(staging, target)
        finally:
            Path(staging).unlink(missing_ok=True)
        logger.info("Backup written: %s (%d records)", target, count)
        return count

    def clear_by_pattern(self, pattern: str) -> int:
        return self.clear_keys(self._scan_keys(pattern))

    def clear_keys(self, keys: Iterable) -> int:
        iterator = iter(keys)
        deleted = 0
        while True:
            batch = list(itertools.islice(iterator, 200))
            if not batch:
                return deleted
            with self.client.pipeline(transaction=False) as pipe:
                for key in batch:
                    pipe.delete(key)
                deleted += sum(pipe.execute())

    @staticmethod
    def _records(handle, pattern: str):
        if json.loads(handle.readline()) != {"version": 2, "pattern": pattern}:
            raise ValueError("Backup version or pattern mismatch")
        digest = hashlib.sha256()
        count = 0
        for line in handle:
            row = json.loads(line)
            if set(row) == {"count", "sha256"}:
                if row["count"] != count or row["sha256"] != digest.hexdigest() or handle.read(1):
                    raise ValueError("Backup checksum/count mismatch or trailing data")
                return
            if set(row) != {"key", "value", "expires_at_ms"}:
                raise ValueError("Invalid backup record")
            key, value = _unb64(row["key"]), _unb64(row["value"])
            expiry = row["expires_at_ms"]
            if not value or type(expiry) is not int or expiry < 0:
                raise ValueError("Invalid backup payload or expiry")
            digest.update(line)
            count += 1
            yield key, value, expiry
        raise ValueError("Incomplete backup: missing footer")

    def restore(self, pattern: str, backup_dir: str, *, legacy: bool = False) -> int:
        directory = Path(backup_dir)
        if legacy:
            # Explicit opt-in because old sanitized names could collide and
            # old snapshots did not preserve binary keys or absolute expiry.
            with (directory / self._legacy_filename(pattern)).open(encoding="utf-8") as handle:
                data = json.load(handle)
            records = []
            for key, row in data.items():
                ttl = row.get("ttl", -1)
                if type(ttl) is not int or ttl < -2:
                    raise ValueError("Invalid legacy TTL")
                payload = _unb64(row["value"])
                if not payload:
                    raise ValueError("Invalid legacy payload")
                if ttl not in (-2, 0):
                    records.append((key, payload, max(ttl, 0)))
            for key, value, ttl in records:
                self.client.restore(key, ttl, value, replace=True)
            return len(records)
        target = directory / self._pattern_to_filename(pattern)
        restored = 0
        with target.open("rb") as handle:
            # Validate the entire stream before making any Redis changes.
            for _ in self._records(handle, pattern):
                pass
            handle.seek(0)
            for key, value, expiry in self._records(handle, pattern):
                if expiry:
                    seconds, micros = self.client.time()
                    if expiry <= seconds * 1000 + micros // 1000:
                        continue
                self.client.restore(key, expiry, value, replace=True, absttl=bool(expiry))
                restored += 1
        logger.info("Restored %d records from %s", restored, target)
        return restored
