#!/bin/sh
# Installs or updates pixel-agent-pals for this user. No sudo, no packages, no changes to Claude Code.
set -eu

main() {
  repo="${PIXEL_AGENT_PALS_SOURCE:-https://codeload.github.com/andretmarques/pixel-agent-pals/tar.gz/refs/heads/main}"
  data="${PIXEL_AGENT_PALS_HOME:-$HOME/.local/share/pixel-agent-pals}"
  bin="${PIXEL_AGENT_PALS_BIN:-$HOME/.local/bin}"

  case "$(uname -s)" in
    Darwin|Linux) ;;
    *) echo "pixel-agent-pals runs on macOS and Linux." >&2; exit 1 ;;
  esac

  python=""
  for candidate in "$(command -v python3 || true)" /usr/bin/python3; do
    # A project's own Python can disappear with the project.
    case "$candidate" in "${VIRTUAL_ENV:-none}"/*|"${CONDA_PREFIX:-none}"/*) continue ;; esac
    # On a Mac without the developer tools, /usr/bin/python3 only opens an install window.
    if [ "$candidate" = /usr/bin/python3 ] && [ "$(uname -s)" = Darwin ] && ! xcode-select -p >/dev/null 2>&1; then continue; fi
    if [ -n "$candidate" ] && "$candidate" -c 'import sys; sys.exit(sys.version_info < (3, 9))' >/dev/null 2>&1; then
      python="$candidate"; break
    fi
  done
  if [ -z "$python" ]; then echo "pixel-agent-pals needs Python 3.9 or newer. On a Mac, run 'xcode-select --install', then try again." >&2; exit 1; fi
  if ! command -v curl >/dev/null 2>&1; then echo "pixel-agent-pals needs curl to download." >&2; exit 1; fi
  if [ -e "$data/app" ] && [ ! -f "$data/app/pals.py" ]; then echo "$data/app belongs to something else. Nothing was changed." >&2; exit 1; fi
  if [ -e "$bin/pixel-agent-pals" ] && [ ! -L "$bin/pixel-agent-pals" ]; then echo "$bin/pixel-agent-pals already exists and isn't ours. Nothing was changed." >&2; exit 1; fi

  mkdir -p "$data" "$bin"
  new="$data/app.new"
  rm -rf "$new"; mkdir "$new"
  trap 'rm -rf "$new"' EXIT
  echo "Downloading pixel-agent-pals..."
  curl -fsSL "$repo" -o "$new/app.tar.gz"
  tar -xzf "$new/app.tar.gz" -C "$new" --strip-components 1 2>/dev/null || true
  rm "$new/app.tar.gz"
  [ -f "$new/pals.py" ] && [ -f "$new/web/studio.js" ] || { echo "The download is incomplete. Nothing was changed." >&2; exit 1; }
  rm -rf "$data/app"; mv "$new" "$data/app"

  quote() { printf "'%s'" "$(printf %s "$1" | sed "s/'/'\\\\''/g")"; }
  printf '#!/bin/sh\nexec %s %s "$@"\n' "$(quote "$python")" "$(quote "$data/app/pals.py")" > "$data/run"
  chmod +x "$data/run"
  ln -sf "$data/run" "$bin/pixel-agent-pals"
  case ":$PATH:" in *":$bin:"*) ;; *) echo "Note: $bin is not in your PATH, so later run $bin/pixel-agent-pals" ;; esac
  "$data/run" start "$@"
}

main "$@"
