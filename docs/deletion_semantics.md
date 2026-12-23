# Deletion semantics (Phase 4)

This describes what `delete-fact` and `delete-user` do to data **registered in this application's SQLite database**. It is record and derived-artifact deletion. It is **not** model unlearning, secure erasure, or deletion from any external provider.

## Operations

| Operation | Targets |
|---|---|
| `delete_one_fact(user_id, fact_id)` | the fact; every document, chunk and embedding that cites it; every cache entry that depends on it |
| `delete_user(user_id)` | the user row, all facts, all artifacts and embeddings, all cache entries |

`user_id` is taken as the authenticated caller. **There is no authentication**: anyone who can run the CLI can act as any user. What is enforced is scope: a fact that does not belong to `user_id` is rejected exactly like a missing one, with no change except a value-free `deletion_rejected` audit event. No HTTP deletion endpoint is exposed.

## Sequence

1. **Plan** (committed first): request row, manifest of target ids and types, targets marked `pending_deletion`. Pending targets are not retrieved, not served from cache, and cannot gain new derivatives.
2. **Delete** (one transaction): remove all targets, then scan remaining application text for each deleted value (exact match). A hit or a database error rolls back the whole step.
3. **Re-index** retained facts (optional component).
4. **Compact** with `VACUUM` (`secure_delete` is also on).

## Artifacts built from several facts

A document or chunk that contains a deleted fact is **deleted whole**, never edited. For retained facts that shared a deleted **chunk**, new chunks and embeddings are generated from their fact records. Consequences:

- The original document is gone. Retained facts whose chunks survived are not put into a new document.
- If no embedder is available, re-indexing is `skipped`: retained facts that shared a chunk are not retrievable until the same command is run again with an embedder.
- Because this is optional, a request can be `completed` while `retained_reindex` is `skipped` or `failed`. Check the component list.

## Status

| Request status | Meaning |
|---|---|
| `completed` | every required component is `completed` or `not_applicable` |
| `failed` | the delete transaction rolled back: **nothing was removed**; targets stay hidden |
| `partial_failure` | records were removed but a required component (compaction, adapters) did not complete |
| `in_progress` | interrupted; run the same command again |

Component and manifest states are `pending`, `completed`, `failed`, `skipped`, `not_applicable`. Running the same command again retries an unfinished request and is a no-op for a completed one. If the database is locked so badly that even the failure cannot be recorded, the command reports an error and the request stays `in_progress`.

Deleting a whole user after some of their facts were deleted creates a separate request. After a user is deleted, `delete-fact` for one of their old facts is rejected unless that fact had its own earlier request.

## Vector index

There is no separate index. Search reads embedding rows from SQLite, so removing the rows removes them from search; `vector_index` is reported `not_applicable`.

## Adapters

No adapter code exists. If adapter metadata cites the data anyway, records are removed, the adapter is marked `failed` (`adapter_handling_not_implemented`) and the request can only reach `partial_failure`. A fact's training-source link is removed (the manifest keeps the adapter id). For a user, the adapter metadata and the bare user row are kept (`user_record: skipped`). No model files are touched.

## What is kept

Request, manifest, component, re-index and audit rows: opaque ids (including deleted ids), types, counts, timestamps and status codes. No values, questions, text, vectors, or hashes of values. The dataset run record (seed and generator configuration) and the cache HMAC key also remain.

## Not removed or not checked

- External providers, services, or copies made outside this application.
- Backups, filesystem snapshots, rollback-journal disk blocks, SSD remapped blocks.
- Process memory, swap, hibernation files; other running processes and their open results.
- Terminal scrollback, shell history, exported files.
- Model weights and adapter files.
- **The synthetic generator is deterministic**: the retained seed and configuration can regenerate deleted values. This is acceptable only because the data is synthetic, and it matters when interpreting any recovery test.
- Transformed, encoded or paraphrased copies: the residual scan is exact-match.

The file-content tests show that deleted values are absent from the current database file. They say nothing about old disk blocks.

## Commands

```bat
python -m pgmu inspect --config configs\dataset_small.yaml
python -m pgmu delete-fact --user USER_ID --fact FACT_ID --config configs\dataset_small.yaml
python -m pgmu delete-user --user USER_ID --config configs\dataset_small.yaml
python -m pgmu deletion-status --request REQUEST_ID --config configs\dataset_small.yaml
```

Exit code is 0 only when the request is `completed`.
