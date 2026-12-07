# Local validation, 2026-12-07

- Redis 6.0.16 / redis-py 5.0.3: 2,006 keys, 43,840,563-byte archive; backup 0.5579 s, restore and swap 0.5714 s (one local run). Binary values, TTL, hash/list/set/zset, retained old DB, rejected occupied staging DB, and abrupt writer exit preserving the previous archive verified on real Redis.
- MongoDB 8.0.12 / Database Tools 100.20.1: 1,000 documents, 8,234,621-byte archive; backup 0.064 s, staged restore 0.1324 s (one local run). Custom BSON binary subtype, restored index and intact original database verified.
- Unit regression tests cover authenticated encryption/tamper rejection, immutable restore input, and lost SWAPDB acknowledgement with no automatic retry.
- Reproduce with `python scripts/verify_disposable_services.py --redis-server /path/to/redis-server --redis-keys 2000` and `python scripts/verify_disposable_services.py --mongod /path/to/mongod` (mongodump/mongorestore on PATH).
- Not measured: production concurrency, multi-GB throughput, cluster failover, backup resource peaks. Real service probes use temporary owned processes; no production database access.

Results are local observations, not production guarantees or published CI runs.

Final local pytest: 22 passed, 2 skipped (optional explicitly configured Redis test and Windows symlink permission). Separate real Redis and MongoDB probes passed.
