# Development

The runtime only needs the Python 3.10+ standard library. No package installation
or builder is required for the default development checks:

```sh
python3 -B scripts/check.py
python3 -B scripts/check_repository.py
python3 -B scripts/render_demo.py --check
python3 -B -m unittest discover -s tests -v
python3 -B examples/demo/run.py
```

The static check parses all Python with the 3.10 grammar, compiles the AST,
checks indentation and whitespace, and follows local documentation links. Tests
exercise filesystem state, malformed captures, process-level concurrency, the
real CLI and the action's entry point. They use temporary directories; on POSIX,
use a real, non-symlinked temp root with adequate space.

With a working builder, also run:

```sh
python3 -B examples/demo/run.py --buildx
```

This builds an offline scratch-based example, verifies the exported file, checks
an unchanged warm build and compares the edited revision. For release verification, run the [separate five-case gate](docs/live-buildx.md) on a disposable Docker host. Its job is configured in [.github/workflows/ci.yml](.github/workflows/ci.yml).
Never use real secrets in fixtures or attach raw logs to public issues.

**Package locally:** in an environment with setuptools >=77.0.3, wheel and pip
already installed, execute `python3 -m pip wheel --no-index --no-build-isolation
--no-deps . -w /path/to/wheels` (destination outside the source tree). Install
the resulting wheel into a fresh venv with `pip install --no-index --no-deps
/path/to/wheels/buildwhy-0.1.0-py3-none-any.whl`. No package is published by
running either command.

**Layout:** `buildwhy/context.py` scans the local tree; `dockerfile.py` parses the
supported frontend; `progress.py` reduces SolveStatus events to counts;
`compare.py` validates captures and reports differences; `cli.py` handles
capture options, privacy and atomic I/O. The composite action calls the same CLI.

For behavioral changes, add a regression using the public entry point and update
the [evidence contract](docs/evidence.md) if coverage changes. Preserve schema
compatibility or bump the format version; never imply equivalence to a BuildKit
cache key.

For ordinary bugs, use the issue form with a small, invented example that
reproduces the result. For suspected data exposure, follow [SECURITY.md](SECURITY.md)
instead. Maintainers preparing a public repository or tag can use the
[GitHub launch checklist](docs/github-launch.md) and [release notes](CHANGELOG.md).
