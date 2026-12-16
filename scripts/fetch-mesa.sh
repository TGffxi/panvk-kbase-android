#!/bin/sh
# fetch-mesa.sh — clone/fetch the exact pinned Mesa commit from sources.lock
# Usage: ./scripts/fetch-mesa.sh [--work work] [--checkout-only]
set -eu
ROOT="$(cd "$(dirname "$0")/.." && pwd)"
WORK="${1:-$ROOT/work}"
MESA_DIR="$WORK/mesa"
REPO="$(python3 -c "import json;print(json.load(open('$ROOT/sources.lock'))['mesaRepo'])")"
COMMIT="$(python3 -c "import json;print(json.load(open('$ROOT/sources.lock'))['mesaCommit'])")"
mkdir -p "$WORK"
# Fetch only the locked revision, not the entire moving upstream history.
# Preserve existing repositories; a failed network transfer is retriable.
if [ ! -d "$MESA_DIR/.git" ]; then
  git init "$MESA_DIR"
  git -C "$MESA_DIR" remote add origin "$REPO"
fi
attempt=1
until git -C "$MESA_DIR" cat-file -e "$COMMIT^{commit}" 2>/dev/null ||
      git -C "$MESA_DIR" fetch origin "$COMMIT" --depth 1; do
  if [ "$attempt" -ge 3 ]; then
    echo "ERROR: pinned Mesa fetch failed after $attempt attempts" >&2
    exit 1
  fi
  sleep "$attempt"
  attempt=$((attempt + 1))
done
git -C "$MESA_DIR" checkout --detach "$COMMIT"
git -C "$MESA_DIR" reset --hard "$COMMIT"
git -C "$MESA_DIR" clean -fdq -- src/ meson.build meson.options || true
test "$(git -C "$MESA_DIR" rev-parse HEAD)" = "$COMMIT"
git -C "$MESA_DIR" rev-parse HEAD
git -C "$MESA_DIR" describe --tags 2>/dev/null || true
echo "OK mesa=$COMMIT dir=$MESA_DIR"
