# Start here: Redis & Mongo Backup Tool

## Who this is for

Operators needing scoped exports and restores for disposable or separately backed-up Redis and MongoDB environments.

## Three practical use cases

1. Back up keys matching a namespace while preserving binary values and absolute expiration.
2. Validate a backup before writing to a disposable destination.
3. Keep staged MongoDB archives and use explicit legacy restore for old files.

## First experience

Run `python main.py --help` after installing [requirements](../requirements.txt). Read [backup integrity and compatibility](../README.md#backup-integrity-and-compatibility). Test on a dedicated database, never on a production keyspace during onboarding.

## Where it fits

Streaming and checksum validation reduce memory use and detect incomplete Redis backups. SCAN is not a consistent point-in-time snapshot and restore is not atomic; native backup/replication may be more appropriate for full-database recovery.

## Inspectable evidence

[Backup regression tests](../tests/test_backup.py).

## Feedback

[Report installation friction or a reproducible issue](https://github.com/dibbed/redis-mongo-backup-tool/issues/new/choose). Include OS, version, minimal reproduction and expected versus actual behavior. Never include API keys, personal data or production backups.


## Verified first step (2026-12-07)

```sh
python main.py --help
```

Exited successfully in a fresh Python 3.12 environment. This verifies only CLI startup or the offline mock; it does not verify a real external service.
