#!/bin/sh
# Installs the app requirements listed in one slot file (one per line) into the
# image's virtualenv. Used by every install slot of the Dockerfile.
#
# Each line is passed to uv whole: a PEP 508 direct reference such as
# `mypkg @ git+https://...` contains spaces and must not be split. Blank lines
# are skipped. GitHub auth is configured from the build secrets for the
# duration of the installs and always removed again before the layer is
# committed, even when an install fails.
set -eu

requirements_file="$1"
[ -s "$requirements_file" ] || exit 0

python /app/scripts/configure_github_auth.py configure
trap 'python /app/scripts/configure_github_auth.py cleanup' EXIT

while IFS= read -r requirement || [ -n "$requirement" ]; do
    [ -n "$requirement" ] || continue
    uv pip install --python /app/.venv/bin/python "$requirement"
done < "$requirements_file"
