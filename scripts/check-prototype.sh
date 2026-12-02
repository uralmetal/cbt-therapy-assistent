#!/usr/bin/env bash
set -euo pipefail
# Upstream prototype fixture additions approved for the MVP branch.
base="${1:-d2c39112f78cdf1f02bc381c2157567843e5241e}"
cd "$(git rev-parse --show-toplevel)"
git diff --exit-code "$base" HEAD -- prototypes/api/
status="$(git status --porcelain --untracked-files=all --ignored -- prototypes/api/)"
if [[ -n "$status" ]]; then
    printf '%s\n' "$status" >&2
    exit 1
fi
python3 - "$base" <<'PY'
import pathlib
import subprocess
import sys

base = sys.argv[1]
root = pathlib.Path("prototypes/api")
tracked = subprocess.check_output(
    ["git", "ls-tree", "-rz", base, "--", str(root)]
).split(b"\0")
expected = set()
parents = {root}
for entry in filter(None, tracked):
    record, name = entry.split(b"\t", 1)
    mode, _, object_id = record.split()
    path = pathlib.Path(name.decode())
    expected.add(path)
    parents.update(parent for parent in path.parents if root in parent.parents)
    original = subprocess.check_output(["git", "cat-file", "blob", object_id.decode()])
    if path.is_symlink() or path.read_bytes() != original:
        sys.exit(f"Protected path changed: {path}")
    if bool(path.stat().st_mode & 0o111) != (mode == b"100755"):
        sys.exit(f"Protected mode changed: {path}")
actual = set(root.rglob("*"))
if actual != expected | (parents - {root}):
    sys.exit(f"Protected tree changed: {actual.symmetric_difference(expected | (parents - {root}))}")
print("Protected prototype verified against", base)
PY
