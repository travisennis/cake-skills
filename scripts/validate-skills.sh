#!/usr/bin/env bash
# Validate the skills in this repo against cake's load-time contract and this
# repo's authoring rules. Exits non-zero on any failure. Run via `just validate`.
#
# Needs Python 3. The YAML frontmatter checks use PyYAML when installed
# (`python3 -m pip install pyyaml`) and otherwise fall back to Ruby's stdlib
# YAML parser. Cake itself is not required.
set -euo pipefail

script_dir="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
python_bin="${PYTHON:-python3}"

if ! command -v "$python_bin" >/dev/null 2>&1; then
    printf 'error: python3 is required to run validation (Python 3 with PyYAML, or Ruby for YAML parsing)\n' >&2
    exit 2
fi

exec "$python_bin" "$script_dir/validate-skills.py" "$@"
