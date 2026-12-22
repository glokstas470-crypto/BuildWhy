# Reporting a security issue

If BuildWhy exposes data that should have stayed local, don't post the data or
the details in a public issue, pull request, screenshot, or CI log.

1. If the repository's Security tab offers **Report a vulnerability**, use that
   private form. Give the affected version, the impact, and a minimal example
   made entirely from invented files and values.
2. If that option is absent, and the repository accepts issues, open a blank
   issue titled **Security contact request**. Ask for a private reporting route
   without describing the problem. If neither option is available, wait for the
   maintainer to provide a private route rather than disclosing details publicly.

This file does not enable private reporting. No dedicated mailbox or response
deadline is advertised.

## Before sharing evidence

A snapshot can identify a project through its paths, stage names, argument
names, and fingerprints. Keyed fingerprints do not hide those names. A raw
BuildKit progress log can contain much more, including command output. Do not
attach real snapshots, raw logs, environment dumps, keys, or credentials, even
with a few strings blacked out. Recreate the behavior in a scratch directory
with made-up names and data. See the [evidence and privacy contract](docs/evidence.md).

If a credential has already been exposed, revoke or rotate it with its issuer.
Removing a public issue, attachment, or log doesn't make the credential safe again.
