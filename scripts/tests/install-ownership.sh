#!/usr/bin/env bash
# Tests install.sh's Linux code-folder ownership without installing anything. Needs root
# and Linux (it changes file owners), so it skips elsewhere.
#   sudo bash scripts/tests/install-ownership.sh
# OS, INSTALL_ROOT and DRY_RUN are read by the sourced installer functions.
# shellcheck disable=SC2034
set -euo pipefail

if [ "$(uname -s)" != Linux ] || [ "$(id -u)" -ne 0 ]; then
  echo "install-ownership: skipped (needs root on Linux)"
  exit 0
fi

here="$(cd "$(dirname "$0")" && pwd)"
work="$(mktemp -d)"
trap 'rm -rf "$work"' EXIT
sed '$d' "$here/../install.sh" > "$work/lib.sh"
# shellcheck disable=SC1091
source "$work/lib.sh"

fail() { printf 'FAIL: %s\n' "$1" >&2; exit 1; }

chmod 0755 "$work"
OS=linux DRY_RUN=0 INSTALL_ROOT="$work/opt"
mkdir -p "$INSTALL_ROOT/tools" "$work/data"
printf '#!/bin/sh\n' > "$INSTALL_ROOT/tools/athena"
chmod 0700 "$INSTALL_ROOT/tools/athena"
ln -s "$work/data" "$INSTALL_ROOT/link"
chown 65534:65534 "$work/data"

lock_code_dir
code_dir_untrusted && fail "a locked folder still counts as untrusted"
[ "$(stat -c '%U %a' "$INSTALL_ROOT/tools/athena")" = "root 755" ] || fail "the entry point is not root 755"
[ "$(stat -c '%u' "$work/data")" = 65534 ] || fail "locking followed a symlink out of the folder"

reset_untrusted_code >/dev/null
[ -e "$INSTALL_ROOT/tools/athena" ] || fail "a trusted folder was removed"

for change in "chown 65534 $INSTALL_ROOT" "chown 65534 $INSTALL_ROOT/tools/athena" "chmod o+w $INSTALL_ROOT/tools"; do
  mkdir -p "$INSTALL_ROOT/tools"
  touch "$INSTALL_ROOT/tools/athena"
  $change
  code_dir_untrusted || fail "not noticed: $change"
  reset_untrusted_code >/dev/null 2>&1
  [ ! -e "$INSTALL_ROOT" ] || fail "kept after: $change"
done
[ -d "$work/data" ] || fail "removing the folder followed a symlink"

echo "install-ownership: ok"
