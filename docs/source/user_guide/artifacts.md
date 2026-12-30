# 🏺 Artifacts

Fetchez workflows can generate new files as well as acquire existing datasets. An artifact is a named output of processing, such as a raster, a vector layer, an inventory, a quality-control report, or an intermediate checkpoint.

Fetchez provides two complementary mechanisms in `fetchez.artifacts`: an execution-scoped catalog for sharing outputs between hooks, and a local persistent cache for reusing completed groups of files across executions.

## Choosing an artifact mechanism

| Mechanism | Lifetime | Purpose |
| --- | --- | --- |
| Entry `artifacts` mapping | Associated with an entry | Track outputs of individual entries |
| `ArtifactCatalog` | One execution | Share named outputs independently of active entries |
| `ArtifactCache` | Across executions | Store and reuse validated, completed file bundles |
| `ArtifactWorkspace` | Context manager | Own temporary working files and clean them up |

Registering a file does not make it persistent or transfer filesystem ownership. Caching a file does not automatically register it in the current execution. These operations are intentionally separate.

## Registering outputs

### Entry-level artifacts

Hooks can attach a generated output to an existing entry:

```python
entry.setdefault("artifacts", {})["processed_raster"] = str(output_path)
```

An artifact key may refer to one path or a list of paths. This is useful when the result belongs to an individual source entry. If the entry is removed from the active collection, its mapping is no longer directly discoverable by downstream hooks.

### Execution-scoped catalog

Use `self.context.artifacts` from a hook to publish an output independently of the active entry list:

```python
artifact = self.context.artifacts.publish(
    "final-dem",
    output_path,
    metadata={"kind": "elevation"},
)
```

Publish only after the output has been successfully written and closed. The catalog does not check file existence, manage file lifetime, or copy data. It is not a persistent index. Each new execution needs its own registrations.

Each `Artifact` record has `name`, `path` (stored as a string), `owner` (optional producer ID), and `metadata` (a dictionary). Treat published metadata as read-only; the frozen record does not make its nested dictionary immutable.

### Producer identity

When an artifact has an identified producer, use `artifact_owner()` to derive its execution identity:

```python
from fetchez.artifacts import artifact_owner

self.context.artifacts.publish(
    "processed_raster", output_path, owner=artifact_owner(module)
)
```

The helper prefers a component's `instance_id` over its registered `name`. A string can also be supplied directly. Ownership describes the producer, not filesystem ownership or the semantic identity of the data. For a collection-wide result without an identified producer, leave `owner=None`.

When an artifact is converted to an active entry, `focus-sink` may use a runtime Scratch module to carry it. This does not change its catalog producer identity. See [Pipeline focus and entry stashes](hooks/focus.md) for runtime ownership rules.

### Publication conflicts

The catalog identifies duplicate registrations by the combination of name, path string, and owner. The same name can therefore identify multiple files or producers.

| `conflict` | Behavior for the same name, path, and owner |
| --- | --- |
| `keep` (default) | Return the existing record without changing metadata |
| `error` | Raise `ValueError` if metadata differs |
| `replace` | Replace the record if metadata differs |

Identical registrations are reused. These policies do not enforce uniqueness of an artifact name across different paths or owners. `add()` is an alias for `publish()`.

## Discovering and consuming artifacts

```python
catalog = self.context.artifacts
reports = catalog.find("qc-report", metadata={"kind": "qc"})
for report in reports:
    print(report.path)
```

`find()` returns all matching records, in registration order. Optional name, owner, and metadata filters are combined; metadata filtering matches the supplied key/value pairs. Omitting `owner` or passing `None` does not restrict ownership.

Use `get()` when exactly one result is expected:

```python
artifact = catalog.get("final-dem")
```

`get()` raises `KeyError` for no match and `ValueError` for multiple matches. `names()` returns distinct registered names in registration order. `discard(artifact)` removes that exact record object and returns whether it was removed; `clear()` removes all registrations. Neither operation deletes files.

### Using artifacts in recipes

The collection-stage `focus-sink` hook replaces active entries with entries for named artifacts:

```yaml
- name: focus-sink
  args:
    target: corrected_raster
    fallback: processed_raster
    required: true
```

If the preferred artifact cannot be resolved, the hook tries the fallback. If neither resolves, it raises when required; otherwise it passes the original entries through. Both names must refer to outputs registered by upstream hooks. The hook does not build, load, or validate cached artifacts automatically.

## Persistent artifact bundles

Some derived products are expensive to generate or consist of several files that need to remain together. `ArtifactCache` provides local persistent storage for these products, separate from source acquisition and discovery caching.

An `ArtifactBundle` represents a completed generation and exposes its directory (`root`), primary file (`path`), and `receipt`. A bundle has exactly one primary file and may have companion files, such as metadata, indexes, or provenance reports.

### Identity and receipts

A cache key is a caller-defined, nonempty string identifying a reusable computation. Include the inputs and all configuration that affects its output, such as region, grid alignment, processing parameters, and algorithm version. Fetchez does not infer these dependencies. See [Identity Guide](identity_guide.md) for stable identity utilities.

An optional `artifact_id` is a caller-supplied identity for the resulting artifact. It is distinct from the cache key and from the receipt ID. `ArtifactReceipt` records the cache key, artifact ID, metadata, and each file's relative path, role, byte size, and SHA-256 digest. Its `receipt_id` is derived from the serialized receipt. `file_digest()` computes a SHA-256 digest of file bytes, not a semantic identity.

Receipts use portable relative POSIX paths. Absolute paths, parent traversal, symlink members, duplicate paths, and the reserved `receipt.json` member are not allowed. Metadata must be compatible with Fetchez's canonical serialization.

## Building or reusing a cached artifact

The following standalone example uses a small text report and a companion JSON file so the cache lifecycle is visible without geospatial dependencies. Real hooks would replace these writes with their processing logic.

```python
from fetchez.artifacts import ArtifactCache, ArtifactCatalog
from fetchez.utils.identity import make_id

cache = ArtifactCache("./derived-cache")
catalog = ArtifactCatalog()  # In a hook, use self.context.artifacts instead.
key = make_id("example:report:v1", {"message": "complete"})

with cache.build(key) as build:
    if build.hit:
        bundle = build.bundle
    else:
        (build.path / "report.txt").write_text("complete\n", encoding="utf-8")
        (build.path / "summary.json").write_text('{}\n', encoding="utf-8")
        bundle = build.commit(
            primary="report.txt",
            companions={"summary.json": "metadata"},
        )

bundle.publish(catalog, "example-report")
print(catalog.get("example-report").path)
```

On a hit, `build.path` points to the existing completed generation: do not modify it. On a miss, it points to an owned staging directory. Close all outputs before committing. `commit()` requires every file in staging to be declared as primary or companion; symlinks, hard-linked files, and unsupported file types are rejected. Companions can also be a sequence of paths, in which case their role is `companion`.

Leaving a build context without committing cleans up staging and does not publish a cache hit. The build object is only valid for committing inside its context. Use the returned bundle's paths, not the old staging paths, after commit.

`bundle.publish()` explicitly registers its primary file in a catalog and adds `cache_key`, `artifact_id`, `receipt`, and `receipt_id` to the registration metadata. It defaults to `conflict="error"`. Companion files remain accessible through the receipt and bundle root; they are not separately registered automatically.

### Cache lookup and rebuild policies

| Operation | Behavior |
| --- | --- |
| `cache.get(key)` | Return a verified bundle, or `None` if no current pointer exists |
| `cache.build(key)` | Lock, recheck, and yield a hit or a staging build |
| `cache.build(key, refresh=True)` | Build a new generation without using the existing hit |
| `cache.build(key, repair=True)` | Permit rebuilding when lookup raises `ArtifactIntegrityError` |

A corrupt or inconsistent current generation is not silently treated as a cache miss. `get()` raises `ArtifactIntegrityError` for detected integrity problems; unrelated I/O or validator exceptions can also propagate. `repair` only catches `ArtifactIntegrityError`. A failed rebuild does not intentionally replace the previous current pointer.

`ArtifactCache(root, timeout=3600, integrity="sha256")` uses a per-key file lock for cooperating writers. The optional `cancelled` callback to `build()` is checked after lock acquisition and during commit; cancellation raises `ArtifactBuildCancelled`. It does not interrupt arbitrary processing or waiting for the lock.

### Integrity and domain validation

The default lookup verifies file sizes and SHA-256 digests. `integrity="size"` checks sizes only and is weaker; it cannot detect same-size content changes. New commits always verify hashes.

A receipt establishes file integrity, not scientific suitability. Supply a caller-defined validator when reuse depends on additional constraints:

```python
def validate_report(bundle):
    return bundle.path.read_text(encoding="utf-8") == "complete\n"

bundle = cache.get(key, validator=validate_report)
```

Validators can also be supplied to `build()` and run on hits and before committing new output. Returning `False` raises `ArtifactIntegrityError`; exceptions raised by the validator propagate. Validators should not mutate files. For geospatial products, an extension might check grid alignment, CRS, band layout, nodata, or domain-specific metadata.

### Publication and lifetime

The cache moves a completed staging directory into a uniquely named generation and atomically updates `current.json` to point to it. The pointer update is the commit point. An interruption may leave an unreferenced generation, but does not expose an incomplete staging directory as a hit.

The cache treats committed generations as immutable. It does not enforce filesystem read-only permissions or automatically prune old generations, because other readers may still hold paths to them. Use a trusted local cache root, require all writers to follow the locking protocol, and coordinate any manual cleanup with active readers. The cache is not a distributed object store or a backup system.

## Temporary artifact workspaces

Use `ArtifactWorkspace` for intermediate files that do not need to be persisted:

```python
from fetchez.artifacts import ArtifactWorkspace

with ArtifactWorkspace() as work:
    temporary = work.path / "intermediate.txt"
    temporary.write_text("temporary data", encoding="utf-8")
    # Consume the temporary output here.
```

The workspace owns its temporary directory and removes it when the context exits, including on exceptions. It never commits automatically. Do not register a workspace path for later hooks unless you first move or copy the completed output to a location with a suitable lifetime.

## Related documentation

- [Pipeline focus and entry stashes](hooks/focus.md) — select artifacts and control active entries.
- [Identity Guide](identity_guide.md) — stable identities for reproducible workflows.
- [Data Persistence](data_persistence.md) — reliability and preservation of source data.
- [Recipes](recipes.md) — compose repeatable workflows.
