import argparse
import logging

from backup_tool.config import (
    ensure_dir,
    get_backup_dir,
    get_mongo_uri,
    get_redis_url,
)
from backup_tool.mongo_manager import MongoBackupManager
from backup_tool.redis_manager import RedisBackupManager
from backup_tool.utils import setup_logging


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="Redis & MongoDB backup/restore/clear utility",
    )
    parser.add_argument(
        "--log-level",
        default="INFO",
        help="Logging level (DEBUG, INFO, WARNING, ERROR)",
    )

    subparsers = parser.add_subparsers(dest="service", required=True)

    # Redis commands
    redis_parser = subparsers.add_parser("redis", help="Redis operations")
    redis_sub = redis_parser.add_subparsers(dest="action", required=True)

    r_common = [
        dict(
            name=["--pattern", "--prefix"],
            kwargs=dict(
                dest="pattern",
                required=True,
                help=(
                    "Key pattern for SCAN (supports *). Quote in shell, e.g. "
                    "'myapp:*'"
                ),
            ),
        ),
        dict(
            name="--backup-dir",
            kwargs=dict(default=get_backup_dir(), help="Backup directory"),
        ),
        dict(
            name="--redis-url",
            kwargs=dict(default=get_redis_url(), help="Redis connection URL"),
        ),
    ]

    r_backup = redis_sub.add_parser("backup", help="Backup Redis keys by prefix")
    for arg in r_common:
        name = arg["name"]
        if isinstance(name, list):
            r_backup.add_argument(*name, **arg["kwargs"])  # type: ignore[arg-type]
        else:
            r_backup.add_argument(name, **arg["kwargs"])  # type: ignore[arg-type]

    r_clear = redis_sub.add_parser("clear", help="Delete Redis keys by prefix")
    for arg in r_common:
        # clear doesn't need backup dir but harmless to accept
        name = arg["name"]
        if isinstance(name, list):
            r_clear.add_argument(*name, **arg["kwargs"])  # type: ignore[arg-type]
        else:
            r_clear.add_argument(name, **arg["kwargs"])  # type: ignore[arg-type]

    r_restore = redis_sub.add_parser("restore", help="Restore Redis keys from backup")
    for arg in r_common:
        name = arg["name"]
        if isinstance(name, list):
            r_restore.add_argument(*name, **arg["kwargs"])  # type: ignore[arg-type]
        else:
            r_restore.add_argument(name, **arg["kwargs"])  # type: ignore[arg-type]

    r_restore.add_argument("--legacy", action="store_true", help="Read the old sanitized JSON backup format")

    r_restore.add_argument('--atomic-swap-db', type=int, help='Full standalone Redis restore into a reserved empty DB, then swap DBs. Requires stopped writers and --pattern *.')

    # Mongo commands
    mongo_parser = subparsers.add_parser("mongo", help="MongoDB operations")
    mongo_sub = mongo_parser.add_subparsers(dest="action", required=True)

    m_common = [
        dict(
            name="--name",
            kwargs=dict(
                required=True,
                help="Database name (exact). Avoid spaces; quote if needed.",
            ),
        ),
        dict(
            name="--backup-dir",
            kwargs=dict(default=get_backup_dir(), help="Backup directory"),
        ),
        dict(
            name="--mongo-uri",
            kwargs=dict(default=get_mongo_uri(), help="MongoDB connection URI"),
        ),
    ]

    m_backup = mongo_sub.add_parser("backup", help="Backup MongoDB database")
    for arg in m_common:
        m_backup.add_argument(arg["name"], **arg["kwargs"])  # type: ignore[arg-type]

    m_clear = mongo_sub.add_parser("clear", help="Drop MongoDB database")
    for arg in m_common:
        # clear doesn't need backup dir but harmless to accept
        m_clear.add_argument(arg["name"], **arg["kwargs"])  # type: ignore[arg-type]

    m_restore = mongo_sub.add_parser("restore", help="Restore MongoDB database from backup")
    for arg in m_common:
        m_restore.add_argument(arg["name"], **arg["kwargs"])  # type: ignore[arg-type]

    m_restore.add_argument("--legacy", action="store_true", help="Read the old database directory format")
    m_restore.add_argument("--target-db", help="Restore modern archive into a different reserved empty database without dropping collections")
    archive = subparsers.add_parser("archive", help="Authenticated streaming archive encryption")
    archive_sub = archive.add_subparsers(dest="action", required=True)
    for action in ("keygen", "encrypt", "decrypt"):
        cmd = archive_sub.add_parser(action)
        cmd.add_argument("--key-file", required=True)
        if action != "keygen":
            cmd.add_argument("--input", required=True)
            cmd.add_argument("--output", required=True)
    return parser


def handle_redis(args: argparse.Namespace) -> None:
    mgr = RedisBackupManager(args.redis_url)
    if args.action == "backup":
        ensure_dir(args.backup_dir)
        count = mgr.backup(args.pattern, args.backup_dir)
        logging.info("Backed up %d records for pattern '%s'", count, args.pattern)
    elif args.action == "clear":
        deleted = mgr.clear_by_pattern(args.pattern)
        logging.info("Deleted %d keys for pattern '%s'", deleted, args.pattern)
    elif args.action == "restore":
        if args.atomic_swap_db is not None:
            if args.legacy or args.pattern != "*":
                raise ValueError("Atomic swap requires a modern full-database backup and --pattern *")
            mgr.restore_atomic_full(args.backup_dir, args.atomic_swap_db)
        else:
            mgr.restore(args.pattern, args.backup_dir, legacy=args.legacy)
    else:
        raise ValueError(f"Unknown redis action: {args.action}")


def handle_mongo(args: argparse.Namespace) -> None:
    mgr = MongoBackupManager(args.mongo_uri)
    if args.action == "backup":
        ensure_dir(args.backup_dir)
        mgr.backup(args.name, args.backup_dir)
    elif args.action == "clear":
        mgr.clear(args.name)
    elif args.action == "restore":
        mgr.restore(args.name, args.backup_dir, legacy=args.legacy, target_db=args.target_db)
    else:
        raise ValueError(f"Unknown mongo action: {args.action}")


def main() -> None:
    parser = build_parser()
    args = parser.parse_args()
    setup_logging(args.log_level)

    try:
        if args.service == "redis":
            handle_redis(args)
        elif args.service == "mongo":
            handle_mongo(args)
        elif args.service == "archive":
            from backup_tool.archive_crypto import generate_key, encrypt_file, decrypt_file
            if args.action == "keygen":
                generate_key(args.key_file)
            elif args.action == "encrypt":
                encrypt_file(args.input, args.output, args.key_file)
            else:
                decrypt_file(args.input, args.output, args.key_file)
        else:
            parser.error("Unknown service")
    except Exception as exc:
        # Avoid dumping connection URIs or credentials from provider exceptions.
        logging.error("Operation failed (%s). Check connection, permissions and backup files.", type(exc).__name__)
        raise SystemExit(1) from None


if __name__ == "__main__":
    main()
