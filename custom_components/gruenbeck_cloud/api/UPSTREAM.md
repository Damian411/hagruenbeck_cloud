# Vendored pygruenbeck_cloud

This private package is imported from [pygruenbeck_cloud 1.3.3](https://github.com/p0l0/pygruenbeck_cloud/tree/31254b60efe248314bb5d4f830792491eac17b21), tag `1.3.3` (annotated tag `71579042fed3713783b53b2a88c12de971779886`, commit `31254b60efe248314bb5d4f830792491eac17b21`). The original MIT copyright and permission notice is retained in `LICENSE`.

Two imports in `models.py` are package-relative. In `pygruenbeck_cloud.py`, discovery accepts softliQ C, D, SE, LB and ME and skips malformed series entries (#46). The typing marker is also retained. The integration uses this local package exclusively (issue #57, migration step 2). The manifest declares the required model dependencies explicitly; HTTP and URL handling continue to use Home Assistant's aiohttp and yarl versions.

The following Git blob IDs document the source and initial local copies (before Phase 2 refactoring):

| File | Upstream | Local |
| --- | --- | --- |
| `__init__.py` | `47aabbe9ccd4ac22d99e2ccc1c1152d84dd2b370` | same |
| `pygruenbeck_cloud.py` | `4ab4a98b5b574adf747689e47d8a34d715f622c7` | `7601542b2ed64627211289edc77764f6e74ca0b5` |
| `const.py` | `e31f7144e0bb6e5611547c83d03bab59ea6d5bc0` | same |
| `exceptions.py` | `d78008e26c6fe9f59a91fccf6f5697d60c351b3c` | same |
| `models.py` | `98e28c94dfa74764540d2807891e2ba99b6d1369` | `7ef4c4b52b4b76861d08b1118e74af27b1dcbfae` |
| `py.typed` | `e69de29bb2d1d6434b8b29ae775ad8c2e48c5391` | same |
| `LICENSE` | `5ae7e11cdb28e6560e1465d401883e5c31ad983f` | same |

## Regression coverage

The initial vendoring tests adapt selected upstream assertions for login, device discovery, and SD/SE device/parameter decoding from `tests/pygruenbeck_cloud_test.py`. They use synthetic inputs and a mocked HTTP transport rather than the upstream local HTTP servers. The recorded upstream authentication responses and cookies are intentionally not copied. Migration step 3 adds direct tests of the vendored client for authentication, HTTP transport, device and parameter operations, and SignalR. All tests use synthetic responses in the existing network-isolated pytest job. See the [API migration validation notes](../../../docs/api-migration-validation.md) for coverage, known limitations, and outstanding real-device validation.

Formatting, lint, and typing hooks initially excluded the five imported Python files to keep the upstream migration reviewable. All five modules are now covered by the normal repository checks. Keep narrowly scoped suppressions only where the model library generates members dynamically or a specific warning has a documented rationale.

## Phase 2: Device model consolidation (#96)

The local `Device` owns the typed measurements and current-poll captures; no parallel device subclass is needed. Partial device details and realtime frames use the existing field aliases and decoders for supplied values only. Unchanged typed histories, alarms and parameters are not serialized into API payloads again. The integration replaces cached nested objects rather than mutating shared history rows.

A parameter GET remains a complete sample (including supported-field discovery). A successful PATCH merges only fields in the confirmed response and preserves previously reported parameter keys until the next complete read. Missing details retain their last values without reporting new measurements; explicit nulls and invalid values retain the existing decoder behavior. Current-poll HTTP and WebSocket capture, priority and fallback rules remain distinct.

The original MIT license and attribution still apply. The model dependency removal is outside this change.

## Phase 2: Initial cleanup (#100)

The package retains `__version__` as the upstream source version used by runtime diagnostics. The direct dependencies `dataclasses-json` and `marshmallow` remain required for model decoding, serialization, validation and error handling. Their replacement is outside the cleanup scope. The original source attribution and MIT license remain unchanged.

The legacy water and salt requests share one decoder and validation path. Each call issues only its original endpoint request and replaces only its own cached history after decoding succeeds. Independent scheduling, retry behavior and the combined history endpoint remain unchanged.
