#!/bin/sh
# Installs the app requirements listed in one slot file (one per line) into the
# image's virtualenv. Used by every install slot of the Dockerfile.
#
# Each line is passed to uv whole: a PEP 508 direct reference such as
# `mypkg @ git+https://...` contains spaces and must not be split. Blank lines
# are skipped. GitHub auth is configured from the build secrets for the
# duration of the installs and removed again before the layer is committed.
# A cleanup that fails must fail the build: the layer would otherwise keep the
# tokens in the git config.
set -eu

requirements_file="$1"
[ -s "$requirements_file" ] || exit 0

cleanup_github_auth() {
    python /app/scripts/configure_github_auth.py cleanup
}

python /app/scripts/configure_github_auth.py configure
# Covers an install that fails part-way; the success path cleans up explicitly.
trap cleanup_github_auth EXIT

while IFS= read -r requirement || [ -n "$requirement" ]; do
    [ -n "$requirement" ] || continue
    # stdin is the requirements file: keep the install from reading it.
    uv pip install --python /app/.venv/bin/python "$requirement" < /dev/null
done < "$requirements_file"

trap - EXIT
cleanup_github_auth
