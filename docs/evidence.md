# What is and is not evidence?

BuildWhy models enough of the standard Dockerfile frontend to compare local
inputs. It does **not** implement the BuildKit solver, recreate a cache database,
or promise that every Dockerfile behaves exactly like this model.

| Evidence | What it establishes | What it cannot establish |
| --- | --- | --- |
| A tracked `COPY`/`ADD` file digest differs | The two captured inputs differ in bytes, type, mode or (for a link) the literal link target | Which of those properties changed; that BuildKit had no reusable cache |
| A file path appears/disappears at the same step | The effective local selection differs; check the working tree and ignores | Whether the file itself was created/deleted, or a rule changed its inclusion |
| Recipe/parameter digest differs | A modeled recipe or supplied public flag differs | Semantic equivalence, actual use of a declared ARG, or the first wall-clock miss |
| One stage consumes another | A known dependency may carry a difference to the selected target | That every dependent output changed or every later layer ran |
| A solve vertex says cached | BuildKit reported cache reuse for a vertex in that run | Which line of the Dockerfile it corresponds to or why other vertices did not reuse cache |
| Completed vertex without a cached marker | The solve stream reported completion without a cached marker | A cache eviction or even a cacheable Dockerfile operation; internal/export vertices count too |

## Modeling boundary

- Only a **local directory** with an in-tree UTF-8 Dockerfile and the standard
  Dockerfile frontend. Remote Git/tar/URL contexts, extra named build contexts
  and Dockerfiles outside the context aren't captured. External references, base
  image resolution, network/package repositories, secret or cache mounts, and
  arbitrary `RUN` effects are not replayed. No filesystem snapshot of the image.
- Statically known earlier-stage `FROM`, `COPY --from` and `RUN --mount=from`
  dependencies are modeled. An identified forward-local reference is rejected;
  define the dependency before its consumer to use BuildWhy. Dynamic references,
  `ONBUILD`, heredocs, external inputs and unknown flags may be opaque. An opaque
  instruction's recipe can still change. A default-stage change is not treated
  as a comparison of identical targets.
- Local `COPY`/`ADD` literals, simple component globs and JSON-form sources are
  supported; a selected directory contributes its children. Archive ADD compares
  the archive input, not its extracted filesystem. A changed ignore-file digest
  is a clue even if it is only a comment. In common `COPY .` builds the ignore
  file or Dockerfile may themselves be copied when not excluded.
- The Dockerfile-specific ignore file replaces, rather than merges with, the
  root `.dockerignore`. Supports POSIX separators, last matching rule, negation
  and whole-component recursive `**` in ignore/exclude patterns. Embedded
  recursive globs are rejected rather than guessed; `COPY` source wildcards
  do not cross directory separators. `--exclude` uses local selection candidates.
  This is a model, not a guarantee of Docker parity for all frontend versions.
- The scanner always excludes entries named `.git` and skips devices/FIFOs,
  so it does not model a build that intentionally consumes them. Symlinks are
  hashed **as links** and never followed; resolved Docker operands can differ.
  POSIX regular file data and permission bits are modeled, but not timestamps,
  UID/GID, xattrs, hardlink topology, or all platform-specific metadata. An
  mtime-only edit is intentionally not reported.
- Use a stable local tree. Common file swaps, directory/ignore edits and input
  growth during reading are rejected; this isn't an atomic snapshot of an
  actively mutating filesystem. Use physical (non-symlinked) context paths.
  On macOS, use `pwd -P` or a physical temp-directory path. Native Windows
  context scanning is not supported; use a Linux checkout under WSL.

## Privacy and sharing

No network requests or Docker execution in the CLI or composite action. No
telemetry. No raw contents, raw Dockerfile lines/commands, build-argument values,
absolute checkout paths, link targets, URLs from ADD, or raw BuildKit logs are
needed in snapshots captured by this program. **File names, stage IDs, argument
names, line numbers, opcodes, opaque-reason codes and equality patterns are not
secret** to a recipient. A sensitive value in a file or stage *name* can therefore
be exposed. Metadata for the entire stage graph is captured; matched input names
are only retained for known dependencies of the captured target. The scanner uses literal source prefixes of reachable instructions to prune unrelated
subtrees before hashing. For example, `COPY web/*.html /site/` can skip a sibling
`archives/` directory but can still read nonmatching files inside `web/`. An
unanchored source such as `*.html`, a broad `COPY .`, or a very large plan
falls back to a full nonignored scan. Warnings about links or special files apply
only to visited candidates. The Dockerfile and active ignore rules are still read;
unsupported or external sources remain unmodeled, not a reason to infer a cache hit.

Default SHA-256 fingerprints are deterministic: public or low-entropy data can
be guessed from an unkeyed snapshot. For private comparisons use a high-entropy
key stored outside the context (one independent key per trust domain):

```sh
(umask 077; python3 -c 'import secrets,sys; sys.stdout.buffer.write(secrets.token_bytes(32))' > "$records/key")
# Pass --key-file "$records/key" to BOTH snapshot commands.
```

HMAC wraps the content, recipe, ignore and argument fingerprints; it does not
hide names, equality, file counts or graph shape. The key is not written to the
snapshot. A nonsecret domain identifier lets comparison reject different keys
(or keyed vs unkeyed mode). This is **not** artifact signing or encryption.
Do not use build arguments for real secrets; use BuildKit's secret mechanism.
Do not commit keys, progress logs or sensitive snapshots, or upload them as
public workflow artifacts. Snapshots and reports are private files (0600 on
POSIX). `attach-progress` preserves the provided snapshot; it is not a sanitizer
for arbitrary third-party JSON. The caller, not BuildWhy, is responsible for
matching a progress stream to the correct build.

## Bounds and format

Snapshots and JSON reports have separate version fields. Only schema 1 snapshots
are accepted. There are no timestamps/host-specific labels in generated snapshots.
For identical local inputs/options/progress and a consistent BuildWhy version,
serialized bytes are stable. Report finding and path samples are bounded;
counts describe the full differences even when names are truncated. Step line
numbers can refer to the old Dockerfile for a deletion; see `line_source`.

Streaming hashing costs time proportional to ordinary file bytes in the visited subtrees. Keep
unrelated large toolchains/caches out of the context. Limits include 8 MiB per
Dockerfile, 1 MiB active ignore file, 4,096 ignore rules/characters per pattern,
160 directory levels, 1 million visited entries, 512 stages, 25,000 instructions
and 1 million selected entries across steps; serialized snapshots max 64 MiB.
Progress parsing has separate record/stream/vertex limits; it never stores logs.
A limit error is an error, not a successful empty report.

References: [Docker cache invalidation](https://docs.docker.com/build/cache/invalidation/),
[build contexts and ignores](https://docs.docker.com/build/concepts/context/),
[Dockerfile reference](https://docs.docker.com/reference/dockerfile/),
[Buildx rawjson](https://docs.docker.com/reference/cli/docker/buildx/build/#progress),
[BuildKit SolveStatus](https://github.com/moby/buildkit/blob/master/client/graph.go).
