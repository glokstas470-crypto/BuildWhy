# GitHub launch checklist

## Repository metadata

**About** (paste into the description):

> Compare Docker build inputs to see which files or arguments changed at a Dockerfile step and which stages may be affected.

**Topics** (enter individually):

```text
docker buildkit buildx dockerfile build-cache github-actions continuous-integration cli python
```

**Optional social preview:** use `docs/assets/social-preview.png` in repository
Settings → Social preview. Committing the PNG does not set it as GitHub's
preview; upload it in Settings if desired. No website URL is required.

## Candidate release

Draft title: **BuildWhy 0.1.0: compare inputs across Docker builds**  
Draft tag: `v0.1.0`. The [0.1.0 changelog](../CHANGELOG.md) is ready to use
as release notes. Keep the two-snapshot requirement and limitations in the copy.
Cite the hosted checks only for the revision they tested. This release is not a PyPI distribution.

The [release verification workflow](https://github.com/glokstas470-crypto/BuildWhy/actions/workflows/ci.yml) runs on pushes; use this checklist for each revision.

## Before publishing

- [ ] Confirm the repository owner, name, license, intended visibility, and
  files to publish. Inspect the exact tree: no captures, raw logs, private
  examples, credentials, or build outputs. Do not turn on publishing or
  create a tag until the owner approves.
- [ ] From a clean checkout, run `python3 -B scripts/check.py`,
  `python3 -B scripts/check_repository.py`, `python3 scripts/render_demo.py --check`,
  `python3 -B -m unittest discover -s tests -v`, and
  `python3 -B examples/demo/run.py`. Check that the default report names
  `web/index.html` at `website` line 5 and lists `release` as potentially affected.
- [ ] **Real Buildx check for each release:** on a disposable Linux host with Docker and system Buildx,
  run `python3 -B scripts/check_live_buildx.py`. This [five-case gate](live-buildx.md)
  checks named COPY vertices and exported bytes for an unchanged warm run,
  mtime-only, ignored-file-only and included-file edits. The shorter
  `python3 -B examples/demo/run.py --buildx` also exercises the fixture. Record the result
  for this exact revision in [verification](verification.md); a skip or
  missing daemon is not a pass.
- [ ] If authorized to create the repository, add the metadata above. Review
  [SECURITY.md](../SECURITY.md), decide how to accept private reports, and
  verify any reporting channel before advertising it.
- [ ] **Hosted check for each release:** on the exact release commit, run and inspect
  **BuildWhy checks** in Actions, including the real fixture and the local
  composite action. A workflow file or a local test is not a hosted result.
  Check both issue forms in GitHub's chooser and preview the PR template.
- [ ] After the required checks pass and publication is approved, draft the
  release against that tested commit, verify the tag and release notes, then
  publish. Publishing to PyPI or the Actions Marketplace is separate and is
  not required to use the repository.

GitHub help: [topics](https://docs.github.com/en/repositories/managing-your-repositorys-settings-and-features/customizing-your-repository/classifying-your-repository-with-topics)
and [social preview](https://docs.github.com/en/repositories/managing-your-repositorys-settings-and-features/customizing-your-repository/customizing-your-repositorys-social-media-preview).
