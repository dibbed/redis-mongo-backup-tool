# Redis & Mongo Backup Tool

Stream binary-safe Redis snapshots and staged MongoDB archives. Verify the backup before restoring, and use a disposable destination first: ordinary restore is destructive and not transactional; an explicit full Redis swap is available.


A small, modular CLI to back up, restore, and clear Redis keyspaces (by pattern) and MongoDB databases. It wraps Redis operations in Python and shells out to MongoDB Database Tools (`mongodump`/`mongorestore`).

[![CI](https://github.com/dibbed/redis-mongo-backup-tool/actions/workflows/ci.yml/badge.svg)](https://github.com/dibbed/redis-mongo-backup-tool/actions/workflows/ci.yml)
![License: MIT](https://img.shields.io/badge/License-MIT-green.svg)
![Python](https://img.shields.io/badge/Python-3.9%2B-blue)

## Features
- Backup and restore Redis keys by pattern (supports `*` wildcard)
- Drop/backup/restore MongoDB databases by exact name
- Environment-based configuration (no secrets in code)
- Simple, readable structure with clear entrypoint

## Requirements
- Python 3.9+
- Redis server (for Redis operations)
- MongoDB Database Tools installed and on PATH for Mongo operations:
  - `mongodump`
  - `mongorestore`

## Installation
```
# clone the repo
git clone https://github.com/dibbed/redis-mongo-backup-tool.git
cd redis-mongo-backup-tool

# optional: create a virtual environment
python -m venv .venv
# Windows
. .venv\\Scripts\\activate
# Linux/macOS
# source .venv/bin/activate

# install dependencies
pip install -r requirements.txt
```

## Usage
```
python main.py --help
```

### Redis
```
# Backup keys matching pattern (use * wildcard). Always quote patterns in shell.
python main.py redis backup --pattern "myapp:*" --backup-dir backups --redis-url redis://localhost:6379/0

# Clear all keys matching pattern (quoted)
python main.py redis clear --pattern "myapp:*" --redis-url redis://localhost:6379/0

# Restore the new streaming JSONL snapshot (quoted)
python main.py redis restore --pattern "myapp:*" --backup-dir backups --redis-url redis://localhost:6379/0
```

### MongoDB
Uses exact database names containing 1–63 ASCII letters, digits, underscores or hyphens. System databases are rejected.
```
# Backup database `myapp` into ./backups (quoted)
python main.py mongo backup --name myapp --backup-dir backups --mongo-uri mongodb://localhost:27017/

# Drop database `myapp`
python main.py mongo clear --name myapp --mongo-uri mongodb://localhost:27017/

# Restore the new MongoDB archive
python main.py mongo restore --name myapp --backup-dir backups --mongo-uri mongodb://localhost:27017/
```

## Configuration
This project does not require a `.env` file. You can optionally set environment variables to configure connections and locations:
- `REDIS_URL` (default: `redis://localhost:6379/0`)
- `MONGODB_URI` (default: `mongodb://localhost:27017/`)
- `BACKUP_DIR` (default: `backups`)
- `LOG_LEVEL` (default: `INFO`)
- `LOG_FILE` (default: `debug.log`, logs also go to console)

Use CLI flags to override per command if preferred.

## Project Structure
```
.
├─ backup_tool/
│  ├─ config.py            # Env-based configuration helpers
│  ├─ mongo_manager.py     # Mongo backup/restore/clear
│  ├─ redis_manager.py     # Redis backup/restore/clear
│  └─ utils.py             # Logging + exception helpers
├─ main.py                 # CLI entrypoint
├─ requirements.txt        # Python dependencies
├─ .gitignore              # Ignore common Python artifacts
├─ LICENSE                 # MIT license
└─ README.md               # This file
```

## Contributing
- Open an issue to discuss planned changes
- Keep PRs focused and small
- Follow existing code style and structure

## License
MIT. See `LICENSE` for details.

## Contact
- GitHub: https://github.com/dibbed

## Backup integrity and compatibility

Redis backups stream binary keys and DUMP payloads into a versioned JSONL file with a collision-resistant pattern filename and checksum/count footer. Files replace an older backup only after successful completion. Restore validates the entire file before writing, preserves absolute expiration (Redis 5+), and skips expired records. SCAN can yield duplicate records and is not a point-in-time database snapshot; use a quiescent source for consistent backups. Restore can partially apply if the destination fails during writing, so test against a disposable database first.

MongoDB uses a staged archive file, preserving the previous archive if mongodump fails. Restore uses --drop for the named database namespace; this replaces collections in the archive and is not transactional.

Old Redis JSON and MongoDB directory backups remain readable via the explicit `--legacy` flag on restore. Old Redis backups cannot reconstruct absolute expiry or binary keys lost by the earlier format. New writes do not overwrite old-format backups.

Both clear and restore are destructive operations. Protect backups from untrusted modification and keep an independent backup. Run `python -m pip install pytest` and `python -m pytest -q`; the CI Redis service tests use disposable keys, and Mongo command tests use mocks.

[Start here: use cases, examples and limitations](docs/START_HERE.md)

## Staged restore and archive encryption

- Regular pattern restore and ordinary MongoDB restore are destructive and may partially apply. Validate against disposable destinations before production use.
- Redis full database replacement: stop all writers, reserve an empty staging DB on the same standalone primary, and run `python main.py redis restore --pattern "*" --backup-dir backups --redis-url redis://localhost:6379/1 --atomic-swap-db 2`. The old live database remains in DB 2 after acknowledged SWAPDB. Do not retry an uncertain swap; inspect both databases first. Not for Redis Cluster, partial patterns, or concurrent writes.
- MongoDB: restore into a different reserved empty database with `python main.py mongo restore --name myapp --target-db myapp_stage --backup-dir backups`. This is not an atomic multi-collection replacement. Partial staging data may remain on failure; inspect it before cleanup.
- Archive encryption is separate from the backup operation: `python main.py archive keygen --key-file backup.key`, then `python main.py archive encrypt --key-file backup.key --input backup.jsonl --output backup.enc`. Use `archive decrypt` with the encrypted input and a new output path before restore. Keep keys offline, separate from backups, and restrict file access (including Windows ACLs). Plaintext input is not deleted. Existing outputs are never overwritten. Authentication failure does not publish plaintext. AES-GCM is a single-message format, subject to its maximum message length.
- See [local integration evidence](docs/VALIDATION_20261207.md).
