# Changelog

## Unreleased

- Stream Redis backups with binary-safe records, checksums and absolute TTL.
- Bound deletion batches and propagate operational failures.
- Stage Mongo archives atomically and repair restore name handling.
- Keep explicit legacy restore support; reject unsafe database names.
- Add unit and disposable Redis integration checks.
