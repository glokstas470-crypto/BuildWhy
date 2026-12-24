![BuildWhy: a highlighted corner in a stack points to the changed input, web/index.html](docs/assets/hero.svg)

# What changed between two Docker builds?

**BuildWhy traces a changed file to the Dockerfile step that uses it.** Compare two snapshots of the same target to see the first step with different inputs in each *reachable* stage, in Dockerfile order rather than wall-clock order. The report names local files at `COPY` or `ADD`, flags recipe changes, and follows their possible impact downstream.

[Try the demo](#try-it-on-a-real-file-change) · [GitHub Actions](#use-it-in-github-actions) · [Кратко на русском](README.ru.md)

A Git diff shows what changed in the repository. A build log shows what the builder did. BuildWhy compares what each step could see in the actual local context, including generated files and applicable ignore rules. That explains where the inputs diverged, **not whether BuildKit missed its cache**.

## Try it on a real file change

With Python 3.10+ on Linux or WSL, clone the project (or open an extracted source archive):

```sh
git clone https://github.com/glokstas470-crypto/BuildWhy.git
cd BuildWhy
```

Run the demo from that directory:

```sh
python3 examples/demo/run.py
```

No Docker, package install or network is needed. The demo edits two files in a temporary copy of a small website. Here is the part of the report that tells you where to look:

```text
  "website" COPY, line 5:
    changed (1): "web/index.html"
Potentially affected stages: "website", "release"
```

The page reaches `release` because it copies from `website`. The edited `local/dev.txt` does **not** appear: the build ignores it. Open the private results directory printed by the demo for both snapshots and the JSON report.

![Terminal showing web/index.html at COPY line 5 and the two potentially affected stages](docs/assets/demo-terminal.png)

[Read the terminal transcript](docs/assets/demo-transcript.txt) · [Inspect the example Dockerfile](examples/demo/context/Dockerfile)

## Compare two builds of your project

Run from the BuildWhy checkout. Point `app` at the directory you actually pass to `docker buildx build`, not necessarily the repository root. Keep the output **outside** that directory.

```sh
app=/absolute/path/to/your/build-context
records=$(mktemp -d)

# Before build A: run after code generation, before the builder consumes the tree.
python3 -m buildwhy snapshot --context "$app" --output "$records/a.json"

# Before build B: prepare its revision and generated files, then capture again.
python3 -m buildwhy snapshot --context "$app" --output "$records/b.json"

python3 -m buildwhy compare "$records/a.json" "$records/b.json"
python3 -m buildwhy compare "$records/a.json" "$records/b.json" --format json
```

Pass the options used by **each real build** when capturing, for example `--dockerfile docker/prod.Dockerfile --target release --platform linux/amd64 --build-arg APP_VERSION`. A bare argument name reads that named environment variable. Record only public build arguments, never credentials. Compare the same effective target with the same BuildWhy version and fingerprint key policy.

In a monorepo, capturing a target that only copies `web/` no longer hashes an unrelated `archives/` directory. No new options are needed. A broad `COPY .` can still require the full context. [Scope and limits](docs/evidence.md#privacy-and-sharing).

For a command available outside this checkout, activate a virtual environment and run `python3 -m pip install .` **from this directory**. Use `buildwhy` in place of `python3 -m buildwhy`.

## Read the evidence

<picture>
  <source media="(max-width: 640px)" srcset="docs/assets/diagnosis-mobile.svg">
  <img src="docs/assets/diagnosis.svg" alt="web/index.html changed at COPY line 5 in website. The release stage copies its result on line 8 and may be affected.">
</picture>

- **A file is listed:** inspect that file and the reported instruction first. A new or missing path can also mean an ignore rule changed. “First” means Dockerfile order *within each stage*, not the wall-clock order of parallel builds.
- **No modeled change:** check whether the runner imported the expected cache, whether it used a different builder or `--no-cache`, and whether a base image, named context or external service changed. BuildWhy does not inspect the cache store or execute `RUN`.
- **Only have yesterday’s plain logs?** They cannot reconstruct uncaptured files. Start capturing now. If both source trees are still available, you can compare them, but that does not recreate historical generated inputs or build outcomes.

**Optional BuildKit evidence:** capture before building, then attach the `--progress=rawjson` stream **from that same build** to its snapshot with `buildwhy attach-progress`. Reports distinguish cached vertices from completions without a cached marker. Counts include internal work; they are not attributed to a particular Dockerfile line. [Commands and CI example](docs/ci.md#capture-observed-progress-if-available).

## Use it in GitHub Actions

These steps run in **one job** after a trusted checkout of this project with `fetch-depth: 2`. Both revisions must contain the bundled demo. The previous revision supplies files only; the action code always comes from the reviewed current checkout.

```yaml
- name: Prepare the first parent's checked-in files
  run: git worktree add --detach "$RUNNER_TEMP/previous" HEAD^
- uses: ./
  id: baseline
  with:
    context: ${{ runner.temp }}/previous/examples/demo/context
    target: release
- uses: ./
  id: current
  with:
    context: examples/demo/context
    target: release
- uses: ./
  id: why
  with:
    mode: compare
    old: ${{ steps.baseline.outputs.path }}
    new: ${{ steps.current.outputs.path }}
    format: json
```

`${{ steps.why.outputs.path }}` is the private report file on that runner. The action does not print it or upload it. For generated inputs, capture in each build job and bring a **trusted** earlier snapshot into the comparison job instead of reconstructing a commit. [Full workflow](examples/github-actions.yml) · [Use a reviewed local copy in another repo](docs/ci.md#local-composite-action).

## Privacy, verification and contributing

The CLI runs locally without a Docker socket, registry token or telemetry. Snapshots omit file contents and raw command lines, but **do expose matched paths, stage and argument names, and fingerprints**. Keep snapshots and raw build logs private. For sensitive comparisons, use the same random key with `--key-file` on both captures. This makes fingerprint guessing harder; it does not hide filenames or encrypt the report. [Evidence, privacy and supported syntax](docs/evidence.md).

For the 0.1.0 release, the [hosted verification workflow](https://github.com/glokstas470-crypto/BuildWhy/actions/workflows/ci.yml) passed 92 tests and ten real Docker builds, including warm-cache, timestamp-only and ignored-file controls. See the [verification record](docs/verification.md) for versions, observations and limitations. On a Docker-enabled machine, run `python3 examples/demo/run.py --buildx` to exercise a baseline, an unchanged warm build and the edited build. The
[release gate](docs/live-buildx.md) adds mtime-only, ignored-file and unused-stage controls
and checks the specific COPY observations against the exported bytes.

[Contributing](CONTRIBUTING.md) · [Security reporting](SECURITY.md) · [Maintainer launch checklist](docs/github-launch.md) · [MIT license](LICENSE)
