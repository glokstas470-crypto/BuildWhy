# Use BuildWhy in CI

Use the same BuildWhy version and fingerprint key policy for both builds. Give it the same *local* Dockerfile, context, target, platform and non-secret build arguments as Buildx. Capture the tree after code generation and before another step changes it. A report compares what was captured, not what an uninstrumented CI job did last week.

## Try it without a CI account

From this checkout, on Linux with Python 3.10+:

```sh
python3 examples/demo/run.py
# Also execute three real builds if Docker, Buildx and a builder are available:
python3 examples/demo/run.py --buildx
```

The example edits a copy of a tiny multi-stage site. Only `web/index.html` is relevant to the `website` stage; the release stage copies its output. Another edit, in `local/dev.txt`, is ignored. The independent `manual` stage is not a dependency of `release`. No demo files in the checkout are edited. Use `--output-dir /path/to/new-directory` to choose where the snapshots and reports are kept. The first build may already be cached; “baseline” does not imply “cold.” Buildx mode checks the exported file contents for every build and discards raw progress in a temporary directory. The example uses `FROM scratch` and does not push an image.

## Local composite action

The supplied [workflow](../examples/github-actions.yml) compares the first parent to HEAD in one job. Copy it to `.github/workflows/buildwhy-example.yml` in a **trusted checkout of this project**; dispatch it on the default branch after the demo context exists in both commits. It needs no cache service or artifact upload. For a different project, place a reviewed copy of the BuildWhy checkout (including `.github/actions/entry.py` and `buildwhy/`) under e.g. `.github/actions/buildwhy/`, change every `uses: ./` to `uses: ./.github/actions/buildwhy`, and set both context paths to the actual Docker build context. If the tool directory lies inside the Docker context, add it to `.dockerignore` unless intentionally copied by the build. Prefer an ephemeral Linux runner with Bash and Python 3.10+; the action does not install runtimes or dependencies.

| Input | Use |
| --- | --- |
| `mode` | `snapshot` (default), `attach-progress`, or `compare`. |
| `context`, `dockerfile` | Local directory relative to workspace (default `.`), and Dockerfile relative to context (default `Dockerfile`). |
| `target`, `platform` | Optional literal values from the build invocation. |
| `build-args` | Public arguments, one **explicit** `NAME=value` per line; no shell expansions, inherited names, or secret values. |
| `progress` | Optional path to the corresponding Buildx rawjson stream, outside the context. |
| `snapshot` | In `attach-progress` mode, the pre-build snapshot for this exact invocation; `progress` is required and must be in runner temp. |
| `key-file` | Optional path to a private fingerprint key outside the context: same random bytes (at least 32) for both snapshots. Pass a path, not the key. |
| `old`, `new`, `format` | Compare two snapshot files, in that order. Format is `text` (default) or `json`. |
| Output: `path` | Absolute path to a new private file under `runner.temp`. Use `${{ steps.ID.outputs.path }}` **in the same job**. Changes alone do not fail a normal comparison. |

Action inputs naming files/directories must point inside the workspace or runner temp. Runner temp must not be inside the build context. The wrapper returns only a filename; it does not log a report or upload anything. For detailed CLI error messages, reproduce the command in a trusted local terminal.

## Capture observed progress, if available

Without progress, a changed input is evidence of a possible invalidation, **not** proof of a miss. Capture immediately before building, then attach events to that snapshot without rescanning the tree. BuildWhy cannot prove these inputs and events came from the same invocation: pair them in the same job and keep the context stable until Buildx has consumed it. The following steps go *after* a trusted checkout and use only the bundled fixture:

```yaml
- uses: ./
  id: inputs
  with:
    context: examples/demo/context
    target: release
- name: Build release into a private local directory
  shell: bash
  run: |
    set -euo pipefail
    umask 077
    docker buildx build --target release --progress=rawjson \
      --output "type=local,dest=$RUNNER_TEMP/release-files" \
      examples/demo/context 2>"$RUNNER_TEMP/build.jsonl"
- uses: ./
  id: after
  with:
    mode: attach-progress
    snapshot: ${{ steps.inputs.outputs.path }}
    progress: ${{ runner.temp }}/build.jsonl
```

For a `docker/build-push-action` job, ensure its actual **path context** matches the directory you snapshot. With the action's default Git context, generated files from preceding workspace steps may not enter the build at all. If you only have the build summary or plain text logs, omit `progress`; don't rename them `.jsonl`.

## Baselines and disclosure

- Compare to a snapshot captured for the previous trusted build on the same target/platform, not merely the most recently uploaded file. Include commit/build identity and instrumentation version in your private artifact naming. Use appropriate access controls and short retention. Keep raw Buildx logs private; they may contain arbitrary command output.
- The adjacent-commit example reconstructs historical **checked-in** files, not generated inputs, runtime flags, or historical BuildKit outcomes. It deliberately does not run any baseline code. For generated inputs, capture after generation in each trusted job instead.
- Snapshots can expose paths, argument names and stable fingerprints; a digest is not encryption. Never pass credentials as build arguments. Use BuildKit secrets for real builds, and keep sensitive paths out of the context. Keep any fingerprint key outside both the context and artifacts.
- Do not execute an action copied from an untrusted PR in a privileged workflow. Do not promote artifacts or cache results from untrusted branches into a trusted baseline. Avoid `pull_request_target` for this workflow. The example uses read-only repository permissions and does not persist checkout credentials. Only deliberately print reviewed reports; arbitrary filenames are not CI commands or safe Markdown.
- Never give the action the Docker socket, a registry token, or write permissions just to analyze snapshots. For the local CLI and action, Docker access is unnecessary. Running actual builds is a separate step.

References: [GitHub composite actions](https://docs.github.com/en/actions/tutorials/create-actions/create-a-composite-action), [GitHub Actions security](https://docs.github.com/en/actions/reference/security/secure-use), [Docker cache invalidation](https://docs.docker.com/build/cache/invalidation/), [Buildx progress and target options](https://docs.docker.com/reference/cli/docker/buildx/build/), [build-push-action: Git vs path context](https://github.com/docker/build-push-action#git-context).
