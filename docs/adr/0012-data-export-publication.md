# ADR 0012 — Data Export Publication Protocol

- 状态：Accepted
- 日期：2026-11-19
- 关联：ADR 0003、ADR 0004、ADR 0007；API、DATA_SCHEMA、SECURITY

## 背景

`data_export.export` writes a data file and an adjacent manifest. A pre-write path guard
does not prevent two independent processes from racing after the guard, and two ordinary
writes can overwrite or mix another operation's files. An interrupted pair also needs
observable disk state without deleting a final artifact that may belong to another writer.

## 决定

1. Keep the public commands, arguments, final names, three VASP series, CSV/JSON formats,
   column definitions, units, and data JSON schema `1.0`. Do not add another VASP parser.
2. New manifests use a separate strict schema `2.0`, a service-generated bounded
   `operation_id`, protocol `manifest-last-no-replace-v1`, state `committed`, and staged
   numeric readback facts. Missing manifest version and exact `1.0` remain legacy V1;
   unknown versions reject. V1 validation reports `legacy_untracked` and never fabricates
   transaction evidence.
3. Validate source records, rows, finite measurements, columns, and warnings before
   publication. Preserve legal nullable measurement values, scientific warnings, and
   partial status independently from publication verification.
4. Stage both files exclusively under the configured output root. Flush, fsync, close, and
   read back staged data and manifest before publication. Recheck declared sources and both
   final targets immediately before publication.
5. Publish data first and manifest last with same-volume hard links, which provide
   no-replace behavior on the supported local filesystem. The manifest link is the commit
   point. Re-read and verify final data and manifest before returning success.
6. On failure, retain final files and expose only the generated operation ID, fixed phase
   and state, relative residual paths, observed size/hash, and cleanup outcome. Automatically
   remove only staging objects whose captured filesystem identity and contents still match
   this operation. Recovery JSONL is a clue and may lag after hard process termination.
7. Do not claim two-file atomicity, power-loss durability, arbitrary network filesystem
   support, or complete hostile TOCTOU/ACL protection. Cross-volume publication, unsupported
   hard links, and Windows sharing violations fail closed; no fallback to replace or ordinary
   overwrite is permitted.

## 备选与理由

Keeping two ordinary writes preserves simple code but allows races and cannot establish
which operation owns a partial pair. Replacing a temporary pair or rolling back final paths
would risk deleting a competitor's artifact. A no-replace data-first/manifest-last sequence
gives each file an independent ownership boundary and a clear commit marker while retaining
inspectable partial state.

## 后果与边界

The protocol improves concurrent publication safety for `data_export` only. A crash may leave
data without a manifest, which must be inspected and validated manually; there is no automatic
resume, overwrite, or final-file cleanup. Legacy V1 manifests remain verifiable but have no
operation identity or publication-state evidence. Persisted V2 paths use forward slashes
and identify the data file adjacent to the manifest. Validation accepts either slash style
in the caller's guarded relative request. The frozen implementation was independently
verified on local Windows NTFS with synthetic and isolated data. The current acceptance scope and
residual limits are recorded in [P0_STATUS](../P0_STATUS.md).

The protocol applies to `data_export` and keeps the public tool arguments described above.
Staged readback verifies persisted data relations. The upstream parser's scientific
acceptance continues to require separate evidence.
