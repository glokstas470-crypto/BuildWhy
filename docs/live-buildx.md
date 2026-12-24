# Live release gate: does the prediction agree with this builder?

Run `python3 -B scripts/check_live_buildx.py` from a trusted checkout on a disposable Linux host with Python 3.10+, Docker Engine and a **system-installed** Buildx plugin. The [CI workflow](../.github/workflows/ci.yml) runs the same command in its own full `ubuntu-24.04` job. The [official runner image inventory](https://github.com/actions/runner-images/blob/main/images/ubuntu/Ubuntu2404-Readme.md) lists the Docker client/server and Buildx. The image changes over time: the gate prints the installed versions, inspected driver/status and reported BuildKit version. It does not assume that inventory data is a passing run.

**Verification status of this distribution:** the offline suite exercised the comparison and evaluator mechanics. The preparation environment did not have a Docker daemon/client; the actual six-case Buildx experiment and GitHub-hosted execution were **not** verified there. Look for a successful `live-buildx` job for the exact revision before treating that revision as live-tested.

## Experiment

The gate copies only the reviewed [public fixture](../examples/demo/context/Dockerfile) into a private temporary directory and changes its test page to a fresh public run identifier. All cases use the same context path, target platform (`linux/amd64`), Docker socket, and cache-enabled `default` Docker driver. It never creates a builder, clears caches, reads a project supplied by the caller, pushes an image, imports an external cache, or uploads an artifact. The fixed Dockerfile uses only `FROM scratch` and `COPY`. On a persistent developer daemon the test can leave a small amount of ordinary builder cache; use a disposable daemon if that matters.

| Case, in order | BuildWhy vs immediately preceding case | Required builder / export observation |
| --- | --- | --- |
| Baseline | Capture only; no “cold” assumption | Identify both completed target COPYs and verify the original exported page bytes. |
| Warm, unchanged | No observed change | Both named target COPYs explicitly cached + completed; exported page unchanged. |
| Only included page’s mtime changes | No observed change | Same positive cache evidence; exported page unchanged. |
| Only ignored `local/dev.txt` contents change | No observed change | Same positive cache evidence; exported page unchanged. |
| Only `docs/manual.txt` in the independent manual stage changes | No observed change for release | Same positive cache evidence; exported page unchanged. |
| Included `web/index.html` contents change | One changed path at `website` COPY, line 5; potentially affected: `website`, `release` | Both precise target COPYs completed without `cached=true`; verify the new page bytes in both exported roots. |

These are six cases, **twelve solves**: first a direct `--target website` diagnostic probe per case, then a full `--target release` build. This ensures that a pruned intermediate stage in a release build is not mistaken for an observed execution. The probe can warm intermediate cache for the following release solve. Each line of the result distinguishes the probe’s `COPY web/ /site/` from the release build’s `COPY --from=website /site/ /srv/`. It does not claim both observations came from one solve.

The script snapshots before either build; only that case’s **release** progress is attached for the subsequent public CLI comparison. The diagnostic code, not the product, checks the named vertices. It accepts exactly the two known fixture instructions by full spelling and scoped target, with optional stage/platform prefixes and step numbers. Updates are joined by vertex digest *within a single solve*. Skipped, failed, ambiguous, malformed or unfinished target vertices cannot count as cache hits. An internal vertex with `cached=true` is never sufficient. The progress parser understands both compact and pretty BuildKit SolveStatus JSON.

**Read the verdict literally.** Fresh public fixture data and changed exported bytes provide independent evidence that the edit reached the image. “Completed without cached=true” reports what the stream said; it does not by itself prove that an arbitrary real CI build missed cache, executed work, or suffered eviction. If client/plugin versions, identifiable fixture vertices, a positive warm-control hit, or completion evidence are unavailable, the gate exits nonzero and reports **INCONCLUSIVE**, not a fabricated pass or miss. A contradicted fixture expectation is a **FAIL**. No raw logs, registry settings, credentials or builder endpoints are printed. Temporary contexts, exports and progress streams are removed after the run.

**Local prerequisites:** the standard default Docker context must resolve to a **local Unix socket** with an existing running `docker`-driver builder. A fresh private `DOCKER_CONFIG` and HOME isolate the gate from your login, remote contexts, credential helpers and per-user plugins. No setup action, external frontend or package fetch is needed; system plugin discovery must already work. This is not a generic remote-builder diagnostic.

The [synthetic evaluator tests](../tests/test_live_plan.py) exercise partial updates, skipped/ambiguous vertices and all five CLI comparisons with a fake build adapter. Those tests do **not** establish any Docker cache behavior.

Primary references: [Docker cache invalidation and mtime](https://docs.docker.com/build/cache/invalidation/), [Buildx rawjson and output options](https://docs.docker.com/reference/cli/docker/buildx/build/), [BuildKit vertex format](https://github.com/moby/buildkit/blob/master/client/graph.go), [frontend instruction labels](https://github.com/moby/buildkit/blob/master/frontend/dockerfile/dockerfile2llb/convert.go).
