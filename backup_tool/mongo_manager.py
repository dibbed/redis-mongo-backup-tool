import hashlib
import logging
import os
import re
import subprocess
import tempfile
from pathlib import Path

from pymongo import MongoClient

logger = logging.getLogger(__name__)


def _validate_name(name: str) -> str:
    if not isinstance(name, str) or not re.fullmatch(r"[A-Za-z0-9_-]{1,63}", name):
        raise ValueError("Use a database name of 1–63 letters, digits, underscores or hyphens")
    if name.lower() in {"admin", "local", "config"}:
        raise ValueError("System databases are not supported")
    return name


class MongoBackupManager:
    """Backup and restore a named MongoDB database via Database Tools."""

    def __init__(self, mongo_uri: str) -> None:
        self.mongo_uri = mongo_uri

    @staticmethod
    def _archive_name(name: str) -> str:
        return f"mongo-{name}-{hashlib.sha256(name.encode()).hexdigest()[:16]}.archive"

    @staticmethod
    def _run(command):
        try:
            subprocess.run(command, check=True)
        except FileNotFoundError:
            raise RuntimeError(f"{command[0]} not found; install MongoDB Database Tools") from None
        except subprocess.CalledProcessError as exc:
            # Avoid printing the full argv, which can include a credential URI.
            raise RuntimeError(f"{command[0]} failed (exit {exc.returncode})") from None

    def clear(self, name: str) -> None:
        db_name = _validate_name(name)
        with MongoClient(self.mongo_uri) as client:
            client.drop_database(db_name)
        logger.info("Dropped database: %s", db_name)

    def backup(self, name: str, backup_dir: str) -> None:
        db_name = _validate_name(name)
        directory = Path(backup_dir)
        directory.mkdir(parents=True, exist_ok=True)
        target = directory / self._archive_name(db_name)
        fd, staging = tempfile.mkstemp(prefix=".mongo-", suffix=".tmp", dir=directory)
        os.close(fd)
        try:
            self._run(["mongodump", "--uri", self.mongo_uri, "--db", db_name, "--archive=" + staging])
            if not Path(staging).is_file() or Path(staging).stat().st_size == 0:
                raise RuntimeError("mongodump did not produce an archive")
            with open(staging, "r+b") as handle:
                os.fsync(handle.fileno())
            os.replace(staging, target)
        finally:
            Path(staging).unlink(missing_ok=True)
        logger.info("Backup written: %s", target)

    def restore(self, name: str, backup_dir: str, *, legacy: bool = False, target_db: str | None = None) -> None:
        db_name = _validate_name(name)
        directory = Path(backup_dir)
        if target_db is not None:
            target_db = _validate_name(target_db)
            if legacy or target_db == db_name:
                raise ValueError("Staged restore requires a modern archive and a different database")
        if legacy:
            source = directory / db_name
            if not source.is_dir() or source.is_symlink() or not any(source.glob("*.bson")):
                raise FileNotFoundError("Legacy MongoDB dump directory missing or empty")
            options = ["--db", db_name, str(source)]
        else:
            source = directory / self._archive_name(db_name)
            if source.is_symlink() or not source.is_file() or source.stat().st_size == 0:
                raise FileNotFoundError("MongoDB archive missing or empty")
            options = ["--archive=" + str(source), "--nsInclude", db_name + ".*"]
        if target_db is not None:
            with MongoClient(self.mongo_uri, serverSelectionTimeoutMS=5000) as client:
                if client[target_db].list_collection_names():
                    raise ValueError("Reserved staging database must be empty")
            options.extend(["--nsFrom", db_name + ".*", "--nsTo", target_db + ".*"])
        else:
            options.insert(0, "--drop")
        self._run(["mongorestore", "--uri", self.mongo_uri, "--stopOnError", *options])
        logger.info("Restored database: %s", target_db or db_name)
