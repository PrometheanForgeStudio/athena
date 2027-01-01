#!/usr/bin/env bash
# Athena installer for Linux and macOS.
#
#   curl -fsSL https://github.com/PrometheanForgeStudio/athena/releases/latest/download/install.sh | bash
#   curl -fsSL …/install.sh | bash -s -- --version 0.2.0
#   sudo bash install.sh --wheel dist/athena_server-0.2.0-py3-none-any.whl   # unreleased build
#
# What it does:
#   1. macOS: installs Homebrew if missing.
#   2. Linux: installs Docker Engine if missing (skip with --no-runtime).
#      macOS: installs Colima + Docker CLI + Compose with Homebrew if missing.
#   3. Installs uv (https://github.com/astral-sh/uv) if missing.
#   4. Installs the Athena server from the GitHub release with `uv tool install`.
#   5. macOS: puts Homebrew and the `athena` command on PATH in your shell profile
#      (Linux installs `athena` to /usr/local/bin, which is already on PATH).
#   6. Registers Athena as a service: systemd on Linux (as you), launchd on macOS (as you).
#      On Linux the code in /opt/athena belongs to root; only /var/lib/athena is yours.
#
# Windows: use install.ps1 instead.

set -euo pipefail

REPO="PrometheanForgeStudio/athena"
PORT=80
HOMEBREW_SCRIPT="https://raw.githubusercontent.com/Homebrew/install/HEAD/install.sh"

VERSION=""
WHEEL=""
DRY_RUN=0
NO_RUNTIME=0
UNINSTALL=0
PURGE=0
# Set to `sudo` on Linux when the script was piped in and can't be re-exec'd as
# root; `run` then prefixes root commands with sudo. Empty/unset otherwise.
SUDO=""
INSTALLING_USER=""

usage() {
  cat <<EOF
Athena installer (Linux / macOS)

Usage: install.sh [options]

Options:
  --version <x.y.z>  Install a specific version (default: latest release, or
                     the newest pre-release while there is no stable one)
  --wheel <path|url> Install this server wheel instead of a release
                     (from scripts/build-wheel.sh; for testing unreleased code)
  --no-runtime       Don't install a container runtime (Docker Engine / Colima)
  --dry-run          Print what would be done without changing anything
  --uninstall        Remove Athena (keeps data unless --purge is given)
  --purge            With --uninstall, also delete Athena's data directory
  -h, --help         Show this help
EOF
}

say()  { printf '\033[1;34m==>\033[0m %s\n' "$*"; }
warn() { printf '\033[1;33mwarning:\033[0m %s\n' "$*" >&2; }
die()  { printf '\033[1;31merror:\033[0m %s\n' "$*" >&2; exit 1; }
has()  { command -v "$1" >/dev/null 2>&1; }

# Runs a command, or only prints it with --dry-run. On Linux, when the script
# was piped in and couldn't be re-exec'd as root, root commands run with sudo.
run() {
  if [ "$DRY_RUN" -eq 1 ]; then
    printf '  [dry-run] %s\n' "$*"
  else
    if [ "$OS" = linux ] && [ -n "${SUDO:-}" ]; then
      "$SUDO" "$@"
    else
      "$@"
    fi
  fi
}

parse_args() {
  while [ $# -gt 0 ]; do
    case "$1" in
      --version) [ $# -ge 2 ] || die "--version needs a value"; VERSION="${2#v}"; shift 2 ;;
      --wheel) [ $# -ge 2 ] || die "--wheel needs a path or URL"; WHEEL="$2"; shift 2 ;;
      --no-runtime) NO_RUNTIME=1; shift ;;
      --dry-run) DRY_RUN=1; shift ;;
      --uninstall) UNINSTALL=1; shift ;;
      --purge) PURGE=1; shift ;;
      -h|--help) usage; exit 0 ;;
      *) die "unknown option: $1 (see --help)" ;;
    esac
  done
}

# Prints 32 or 64 for the userland's word size (empty when unknown).
userland_bits() {
  if command -v dpkg >/dev/null 2>&1; then
    case "$(dpkg --print-architecture 2>/dev/null)" in
      armhf|armel|i386) echo 32; return ;;
      amd64|arm64) echo 64; return ;;
    esac
  fi
  if command -v getconf >/dev/null 2>&1; then
    getconf LONG_BIT 2>/dev/null || true
  fi
}

detect_platform() {
  OS="$(uname -s)"
  ARCH="$(uname -m)"
  case "$OS" in
    Linux)
      OS=linux
      DISTRO="unknown"
      if [ -r /etc/os-release ]; then
        # shellcheck disable=SC1091
        DISTRO="$(. /etc/os-release && echo "${ID:-unknown}")"
      fi
      INSTALL_ROOT="/opt/athena"
      DATA_DIR="/var/lib/athena"
      BIN_DIR="/usr/local/bin"
      ;;
    Darwin)
      OS=darwin
      DISTRO="macos-$(sw_vers -productVersion 2>/dev/null || echo unknown)"
      INSTALL_ROOT="$HOME/.local/share/athena"
      DATA_DIR="$HOME/Library/Application Support/Athena"
      BIN_DIR="$HOME/.local/bin"
      ;;
    *) die "unsupported OS: $OS. On Windows use install.ps1." ;;
  esac
  case "$ARCH" in
    x86_64|amd64) ARCH=amd64 ;;
    aarch64|arm64) ARCH=arm64 ;;
    *) die "unsupported architecture: $ARCH (amd64 and arm64 are supported)" ;;
  esac
  # 32-bit Raspberry Pi OS on a Pi 4/5 boots a 64-bit kernel, so uname says
  # aarch64 while the userland (Python, wheels, Docker) is 32-bit armhf.
  if [ "$OS" = linux ] && [ "$(userland_bits)" = 32 ]; then
    die "this system's userland is 32-bit; Athena needs a 64-bit OS (on a Raspberry Pi, install 64-bit Raspberry Pi OS)"
  fi
  say "Platform: $OS/$ARCH ($DISTRO)"
}

# Marks the PATH lines this installer adds to a shell profile, so uninstall finds them.
PATH_MARK="# Added by the Athena installer"
# The line that puts `athena` (in ~/.local/bin on macOS) on PATH; $HOME expands when the profile runs.
# shellcheck disable=SC2016
ATHENA_PATH_LINE='export PATH="$HOME/.local/bin:$PATH"'

# Linux runs Athena as a system service for the installing user; macOS as a launch agent.
# On Linux the install writes to /opt/athena, /var/lib/athena and /usr/local/bin
# and manages the systemd service, so it needs root. Rather than making the user
# run the whole script as root, elevate here: re-exec the script with sudo when
# it's a file (`bash install.sh`, `./install.sh`), and when it was piped in
# (`curl … | bash`, which can't be re-exec'd) run root commands with sudo via
# `run`. macOS must run as a normal user (Homebrew and Colima are per-user).
# `check_privileges` deliberately references the script's arguments: when it
# re-execs with sudo it must forward them (`exec sudo bash "$0" "$@"`) so a
# `--version`/`--wheel`/… given on the command line survives the elevation.
# shellcheck disable=SC2120
check_privileges() {
  if [ "$OS" = darwin ]; then
    if [ "$(id -u)" -eq 0 ]; then
      die "on macOS run the installer as your normal user, not root (Homebrew and Colima are per-user)"
    fi
    return
  fi
  # Linux: the script runs as the invoking user; privileged steps self-elevate
  # with sudo. The service runs as that user and owns the data; the code in
  # /opt/athena stays root's, because `sudo athena update` runs it as root.
  if [ "$(id -u)" -eq 0 ]; then
    # Already root (e.g. sudo bash install.sh): prefer the original user.
    if [ -n "${SUDO_USER:-}" ]; then
      INSTALLING_USER="$SUDO_USER"
    else
      INSTALLING_USER="$(id -un)"
    fi
    SUDO=""
    # `sudo` may keep the caller's HOME: root must not take curl or uv settings, or
    # cached packages, from a folder that user can write.
    export HOME=/root
    unset XDG_CACHE_HOME XDG_CONFIG_HOME XDG_DATA_HOME
    return
  fi
  INSTALLING_USER="$(id -un)"
  if [ "$DRY_RUN" -eq 1 ]; then
    warn "not root: a real install on Linux needs sudo for privileged steps"
    return
  fi
  has sudo || die "on Linux the installer needs sudo to install to /opt/athena and /usr/local/bin"
  SUDO=sudo
  say "Running as $(id -un); privileged steps will use sudo"
}

resolve_version() {
  if [ -n "$WHEEL" ]; then
    # athena_server-<version>-py3-none-any.whl
    VERSION="$(basename "$WHEEL" | sed -n 's/^athena_server-\([^-]*\)-.*\.whl$/\1/p')"
    [ -n "$VERSION" ] || die "--wheel must point to an athena_server-<version>-….whl file"
    case "$WHEEL" in
      http://*|https://*) ;;
      *)
        [ -f "$WHEEL" ] || die "wheel not found: $WHEEL"
        # Absolute, because uv runs from another directory.
        WHEEL="$(cd "$(dirname "$WHEEL")" && pwd)/$(basename "$WHEEL")"
        ;;
    esac
    return
  fi
  if [ -n "$VERSION" ]; then return; fi
  say "Looking up the latest Athena release"
  has curl || die "curl is required"
  local api="${ATHENA_RELEASES_API:-https://api.github.com/repos/$REPO}"
  # `releases/latest` skips pre-releases, so while only release candidates exist
  # (v0.1.0-rc.N) it answers 404; then take the newest release of any kind.
  VERSION="$(curl -fsSL "$api/releases/latest" 2>/dev/null | release_tag)" || true
  if [ -z "$VERSION" ]; then
    VERSION="$(curl -fsSL "$api/releases?per_page=1" 2>/dev/null | release_tag)" || true
    [ -z "$VERSION" ] || say "No stable release yet; using pre-release $VERSION"
  fi
  [ -n "$VERSION" ] || die "no Athena release found yet at https://github.com/$REPO/releases"
}

# Prints the version from the first "tag_name" in GitHub release JSON on stdin.
release_tag() {
  sed -n 's/.*"tag_name": *"v\{0,1\}\([^"]*\)".*/\1/p' | head -n1
}

install_runtime_linux() {
  if has docker; then
    say "Docker found: $(docker --version 2>/dev/null || echo unknown version)"
    return
  fi
  say "Installing Docker Engine"
  case "$DISTRO" in
    ubuntu|debian|raspbian|fedora|centos|rhel|rocky|almalinux)
      # Docker's official convenience script (Moby, Apache-2.0); installs Engine + Compose v2.
      if [ "$DRY_RUN" -eq 1 ]; then
        printf '  [dry-run] curl -fsSL https://get.docker.com | sh\n'
      else
        curl -fsSL https://get.docker.com | ${SUDO:+sudo } sh
      fi
      ;;
    arch|manjaro|endeavouros) run pacman -Sy --noconfirm --needed docker docker-compose ;;
    opensuse*|sles) run zypper --non-interactive install docker docker-compose ;;
    alpine) run apk add --no-cache docker docker-cli-compose ;;
    *) warn "don't know how to install Docker on '$DISTRO'. Install Docker Engine or Podman yourself; Athena will detect it."; return ;;
  esac
  if has systemctl; then
    run systemctl enable --now docker
  elif has rc-update; then
    run rc-update add docker default
    run service docker start
  fi
}

# Prints the brew binary, also when Homebrew is installed but not on this shell's PATH.
find_brew() {
  if has brew; then command -v brew; return; fi
  local b
  for b in /opt/homebrew/bin/brew /usr/local/bin/brew; do
    if [ -x "$b" ]; then echo "$b"; return; fi
  done
}

# Installs Homebrew if missing and puts it on this script's PATH.
install_homebrew() {
  BREW="$(find_brew)"
  if [ -n "$BREW" ]; then
    say "Homebrew found: $("$BREW" --version 2>/dev/null | head -n1)"
  else
    say "Installing Homebrew"
    if [ "$DRY_RUN" -eq 1 ]; then
      printf '  [dry-run] sudo -v; curl -fsSL %s | NONINTERACTIVE=1 bash\n' "$HOMEBREW_SCRIPT"
      BREW=/opt/homebrew/bin/brew
      [ "$ARCH" = arm64 ] || BREW=/usr/local/bin/brew
      return
    fi
    # Homebrew's installer needs sudo but must not run as root. NONINTERACTIVE skips its
    # "press RETURN" prompt and only uses sudo credentials that are already cached, so ask
    # for the password first: sudo reads it from the terminal, also under `curl | bash`.
    # Without a terminal (CI) that only works when sudo needs no password.
    if ! sudo -n true 2>/dev/null; then
      ( : </dev/tty ) 2>/dev/null \
        || die "Homebrew needs an administrator's password: run the installer in a terminal, or install Homebrew first (https://brew.sh)"
      # shellcheck disable=SC2024 # The redirect is sudo's own stdin: its password prompt reads the terminal.
      sudo -v </dev/tty || die "Homebrew needs an administrator's password to install"
    fi
    local tmp
    tmp="$(mktemp -d)"
    curl -fsSL -o "$tmp/install.sh" "$HOMEBREW_SCRIPT" || die "could not download $HOMEBREW_SCRIPT"
    NONINTERACTIVE=1 /bin/bash "$tmp/install.sh" </dev/null || die "the Homebrew installer failed"
    rm -rf "$tmp"
    BREW="$(find_brew)"
    [ -n "$BREW" ] || die "Homebrew was installed but its brew command wasn't found"
  fi
  # brew shellenv sets PATH, MANPATH and HOMEBREW_* for the rest of this script.
  eval "$("$BREW" shellenv)"
}

install_runtime_macos() {
  if has colima && has docker; then
    local colima_version
    colima_version="$(colima version 2>/dev/null || true)"
    say "Colima found: ${colima_version%%$'\n'*}"
  else
    say "Installing Colima, Docker CLI and Docker Compose with Homebrew"
    run "$BREW" install colima docker docker-compose
    # Make `docker compose` (plugin form) find Homebrew's compose binary.
    run mkdir -p "$HOME/.docker/cli-plugins"
    run ln -sfn "$("$BREW" --prefix 2>/dev/null || dirname "$(dirname "$BREW")")/opt/docker-compose/bin/docker-compose" "$HOME/.docker/cli-plugins/docker-compose"
  fi
  if has colima && colima status >/dev/null 2>&1; then
    say "Colima is running"
  else
    say "Starting Colima"
    run colima start
  fi
}

# The login profile of the user's shell: the file new terminal windows read PATH from.
# bash reads ~/.bash_profile instead of ~/.profile when it exists, so a new ~/.bash_profile
# would hide ~/.profile (on Ubuntu that is what loads ~/.bashrc): use it only if it's there.
shell_profile() {
  case "$(basename "${SHELL:-/bin/zsh}")" in
    zsh) echo "${ZDOTDIR:-$HOME}/.zprofile" ;;
    bash) if [ -e "$HOME/.bash_profile" ]; then echo "$HOME/.bash_profile"; else echo "$HOME/.profile"; fi ;;
    *) echo "$HOME/.profile" ;;
  esac
}

# Appends one line, tagged with PATH_MARK, to the shell profile.
add_profile_line() {
  local profile="$1" line="$2"
  say "Adding to $profile: $line"
  if [ "$DRY_RUN" -eq 1 ]; then return; fi
  printf '\n%s\n%s\n' "$PATH_MARK" "$line" >> "$profile"
}

# macOS: puts Homebrew and the `athena` command on PATH for new terminals.
setup_path_macos() {
  local profile
  profile="$(shell_profile)"
  if [ -n "${BREW:-}" ] && ! grep -qs 'brew shellenv' "$profile"; then
    add_profile_line "$profile" "eval \"\$($BREW shellenv)\""
  fi
  # The login PATH without this script's changes: a fresh login shell's PATH.
  # shellcheck disable=SC2016 # $PATH must expand in the login shell, not here.
  case ":$(env -i HOME="$HOME" /bin/sh -lc 'echo "$PATH"' 2>/dev/null):" in
    *":$BIN_DIR:"*) ;;
    *)
      if ! grep -qsF "$BIN_DIR" "$profile" && ! grep -qsF "\$HOME/.local/bin" "$profile"; then
        add_profile_line "$profile" "$ATHENA_PATH_LINE"
      fi
      ;;
  esac
  say "Open a new terminal window to use athena and brew (or run: source $profile)"
}

# Removes the `athena` PATH line this installer added. Homebrew's line stays:
# Homebrew isn't uninstalled.
remove_path_macos() {
  local profile tmp
  profile="$(shell_profile)"
  grep -qsF "$PATH_MARK" "$profile" || return 0
  grep -qsF "$ATHENA_PATH_LINE" "$profile" || return 0
  say "Removing Athena's PATH line from $profile"
  if [ "$DRY_RUN" -eq 1 ]; then return; fi
  tmp="$(mktemp)"
  awk -v mark="$PATH_MARK" -v line="$ATHENA_PATH_LINE" '
    $0 == mark { held = $0; next }
    held != "" && $0 == line { held = ""; next }
    held != "" { print held; held = "" }
    { print }
    END { if (held != "") print held }
  ' "$profile" > "$tmp" && cat "$tmp" > "$profile"
  rm -f "$tmp"
}

install_uv() {
  # Linux runs uv as root, so only Athena's own root-owned copy will do: one found
  # on PATH may belong to a user.
  if [ "$OS" = linux ] && [ -x "$INSTALL_ROOT/bin/uv" ]; then
    UV="$INSTALL_ROOT/bin/uv"
    say "uv found: $UV"
    return
  fi
  if [ "$OS" = darwin ] && has uv; then
    UV="$(command -v uv)"
    say "uv found: $("$UV" --version)"
    return
  fi
  say "Installing uv"
  run mkdir -p "$INSTALL_ROOT/bin"
  if [ "$DRY_RUN" -eq 1 ]; then
    printf '  [dry-run] curl -LsSf https://astral.sh/uv/install.sh | UV_INSTALL_DIR=%s UV_NO_MODIFY_PATH=1 sh\n' "$INSTALL_ROOT/bin"
  else
    curl -LsSf https://astral.sh/uv/install.sh | ${SUDO:+sudo } env ${SUDO:+HOME=/root} UV_INSTALL_DIR="$INSTALL_ROOT/bin" UV_NO_MODIFY_PATH=1 sh
  fi
  UV="$INSTALL_ROOT/bin/uv"
}

# Keeps Athena's Python, tools and entry point in Athena-owned directories. The
# settings are passed with `env`, because sudo drops exported variables.
uv_env() {
  UV_VARS=(
    "UV_TOOL_DIR=$INSTALL_ROOT/tools"
    "UV_TOOL_BIN_DIR=$BIN_DIR"
    "UV_PYTHON_INSTALL_DIR=$INSTALL_ROOT/python"
  )
  if [ "$OS" = linux ]; then
    # A system or user Python could belong to someone else; the service user can't
    # write the code folder, so Python can't compile it later.
    UV_VARS+=(HOME=/root UV_PYTHON_PREFERENCE=only-managed UV_COMPILE_BYTECODE=1)
  fi
}

# True when someone other than root can change the Linux code folder.
code_dir_untrusted() {
  [ -e "$INSTALL_ROOT" ] || return 1
  [ -n "$(${SUDO:+$SUDO} find "$INSTALL_ROOT" \( ! -user root -o ! -type l \( -perm -g+w -o -perm -o+w \) \) -print)" ]
}

# Such a folder is replaced, not just re-owned: start from an empty one.
reset_untrusted_code() {
  [ "$OS" = linux ] && code_dir_untrusted || return 0
  warn "$INSTALL_ROOT can be changed by a user other than root; replacing it with a fresh copy"
  # Moved aside first: /opt is root's, so nobody can add files while it is deleted.
  run mv "$INSTALL_ROOT" "$INSTALL_ROOT.old.$$"
  run rm -rf "$INSTALL_ROOT.old.$$"
}

# Root owns the code; everyone else may only read and run it.
lock_code_dir() {
  run chown -R root:root "$INSTALL_ROOT"
  run chmod -R u=rwX,go=rX "$INSTALL_ROOT"
}

# Prints the SHA-256 of a file.
sha256_of() {
  if has sha256sum; then sha256sum "$1" | awk '{print $1}'
  elif has shasum; then shasum -a 256 "$1" | awk '{print $1}'
  else die "sha256sum or shasum is required to verify the download"
  fi
}

# Checks <file> against its entry in a SHA256SUMS file; aborts on a missing entry or a mismatch.
verify_checksum() {
  local file="$1" sums="$2" name expected actual
  name="$(basename "$file")"
  expected="$(awk -v n="$name" '{f=$2; sub(/^\*/, "", f)} f == n {print $1; exit}' "$sums")"
  [ -n "$expected" ] || die "SHA256SUMS has no entry for $name; refusing to install"
  actual="$(sha256_of "$file")"
  [ "$actual" = "$expected" ] || die "checksum mismatch for $name (expected $expected, got $actual); refusing to install"
  say "Checksum OK: $name"
}

# The wheel's file name uses the PEP 440 version: the release tag v0.1.0-rc.1 holds
# athena_server-0.1.0rc1-py3-none-any.whl. A final version is unchanged.
wheel_version() {
  printf '%s' "$1" | sed -E 's/([0-9])[-.]?(a|b|rc)\.?([0-9]+)$/\1\2\3/'
}

# Downloads the release wheel and SHA256SUMS into $1 and verifies the wheel.
download_release_wheel() {
  local dir="$1" base="https://github.com/$REPO/releases/download/v$VERSION"
  local name
  name="athena_server-$(wheel_version "$VERSION")-py3-none-any.whl"
  has curl || die "curl is required"
  say "Downloading Athena $VERSION and its checksums"
  curl -fsSL -o "$dir/$name" "$base/$name" || die "could not download $base/$name"
  curl -fsSL -o "$dir/SHA256SUMS" "$base/SHA256SUMS" || die "could not download $base/SHA256SUMS; refusing to install an unverified wheel"
  verify_checksum "$dir/$name" "$dir/SHA256SUMS"
  VERIFIED_WHEEL="$dir/$name"
}

install_athena() {
  local source="$WHEEL"
  # `tmp` must stay in scope after this function returns: the EXIT trap below
  # (set in the download branch) references `$tmp` when the script exits. If it
  # were `local` here, the trap would fire against an unbound variable under
  # `set -u` and abort the install with "tmp: unbound variable".
  tmp=""
  say "Installing Athena $VERSION"
  uv_env
  if [ "$OS" = linux ]; then umask 022; fi
  if [ -z "$source" ]; then
    # A release wheel is downloaded and checked against the release's SHA256SUMS first.
    # A --wheel path or URL is the caller's own build and is installed as given.
    if [ "$DRY_RUN" -eq 1 ]; then
      printf '  [dry-run] download and verify athena_server-%s-py3-none-any.whl against SHA256SUMS\n' "$(wheel_version "$VERSION")"
      source="athena_server-$(wheel_version "$VERSION")-py3-none-any.whl"
    else
      tmp="$(mktemp -d)"
      trap 'rm -rf "$tmp"' EXIT
      download_release_wheel "$tmp"
      source="$VERIFIED_WHEEL"
    fi
  else
    case "$source" in
      http://*|https://*) source="athena-server @ $source" ;;
    esac
  fi
  # Only now, with the wheel in hand: a failed download leaves the old install alone.
  reset_untrusted_code
  install_uv
  run mkdir -p "$BIN_DIR" "$DATA_DIR"
  if [ "$OS" = linux ]; then
    run chown -R "$INSTALLING_USER:$INSTALLING_USER" "$DATA_DIR"
    run chmod 0755 "$DATA_DIR"
  fi
  run env "${UV_VARS[@]}" "$UV" tool install --force --python 3.13 "$source"
  if [ "$OS" = linux ]; then lock_code_dir; fi
  say "Registering the Athena service"
  if [ "$OS" = linux ]; then
    run "$BIN_DIR/athena" service install --data-dir "$DATA_DIR" --user "$INSTALLING_USER"
  else
    run "$BIN_DIR/athena" service install --data-dir "$DATA_DIR"
  fi
}

uninstall_athena() {
  say "Uninstalling Athena"
  uv_env
  if [ "$OS" = linux ] && code_dir_untrusted; then
    # Nothing a user could have changed is run as root: remove the service by hand.
    run systemctl disable --now athena || true
    run rm -f /etc/systemd/system/athena.service "$BIN_DIR/athena"
    run systemctl daemon-reload || true
  else
    if [ -x "$BIN_DIR/athena" ] || [ "$DRY_RUN" -eq 1 ]; then
      run "$BIN_DIR/athena" service uninstall || true
    fi
    UV="$INSTALL_ROOT/bin/uv"
    if [ "$OS" = darwin ] && has uv; then UV="$(command -v uv)"; fi
    if [ -x "$UV" ]; then
      run env "${UV_VARS[@]}" "$UV" tool uninstall athena-server || true
    fi
  fi
  run rm -rf "$INSTALL_ROOT"
  if [ "$OS" = darwin ]; then remove_path_macos; fi
  if [ "$PURGE" -eq 1 ]; then
    say "Deleting data in $DATA_DIR"
    run rm -rf "$DATA_DIR"
  else
    say "Kept your data in $DATA_DIR (use --uninstall --purge to delete it)"
  fi
  say "Athena was removed. The container runtime (and on macOS, Homebrew) was left installed."
}

print_done() {
  local ip=""
  if [ "$OS" = linux ]; then
    ip="$(hostname -I 2>/dev/null | awk '{print $1}')" || true
  else
    ip="$(ipconfig getifaddr en0 2>/dev/null || true)"
  fi
  if [ "$DRY_RUN" -eq 1 ]; then
    say "Dry run finished. Athena $VERSION would be served at http://${ip:-localhost}:$PORT"
    return
  fi
  say "Athena $VERSION is installed."
  printf '\n  Open: http://%s:%s\n\n' "${ip:-localhost}" "$PORT"
}

main() {
  parse_args "$@"
  detect_platform
  # Forward the original args: check_privileges re-execs with sudo and passes "$@".
  # shellcheck disable=SC2119
  check_privileges
  if [ "$DRY_RUN" -eq 1 ]; then say "Dry run: nothing will be changed"; fi
  if [ "$UNINSTALL" -eq 1 ]; then
    uninstall_athena
    return
  fi
  resolve_version
  if [ "$OS" = darwin ]; then install_homebrew; fi
  if [ "$NO_RUNTIME" -eq 0 ]; then
    if [ "$OS" = linux ]; then install_runtime_linux; else install_runtime_macos; fi
  fi
  install_athena
  if [ "$OS" = darwin ]; then setup_path_macos; fi
  print_done
}

# Everything is inside main so a partially downloaded script never runs half-way.
main "$@"
