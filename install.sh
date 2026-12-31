#!/usr/bin/env bash
# Installs (or updates) the plugins in this repository into a Hermes home folder. macOS / Linux
# (and Git Bash on Windows). Same behaviour as install.ps1:
#
#   ./install.sh                              # all plugins
#   ./install.sh accounts desktop-extras      # some of them
#   HERMES_HOME=/path/to/hermes ./install.sh  # a Hermes home somewhere else (default: ~/.hermes)
#
# Moves plugin folders it replaces, and the old v1 plugins that 2.0 replaced, into
# <home>/backups/hermes-plugins-<time>/ (nothing is deleted), then copies the chosen plugins into
# <home>/plugins. Never touches .env, config.yaml, plugin-data or any other plugin.
set -euo pipefail

here="$(cd "$(dirname "$0")" && pwd)"
home="${HERMES_HOME:-$HOME/.hermes}"
[ -f "$home/config.yaml" ] || { echo "No Hermes home at $home (no config.yaml). Run Hermes once, or set HERMES_HOME." >&2; exit 1; }

all="accounts desktop-extras netcrawler resourceful publish-guard"
chosen="${*:-$all}"
folders_for() {
  case "$1" in
    accounts) echo "accounts model-providers/accounts" ;;
    desktop-extras|netcrawler|resourceful|publish-guard) echo "$1" ;;
    *) echo "Unknown plugin '$1'. Choose from: $all" >&2; exit 1 ;;
  esac
}
replaced="plugins/provider-keys plugins/nanogpt-accounts plugins/opencode-accounts plugins/nanogpt-image
plugins/session-context plugins/word-suggest plugins/model-providers/free-providers plugins/model-providers/nanogpt
plugins/model-providers/opencode-accounts desktop-plugins/provider-keys desktop-plugins/session-context desktop-plugins/word-suggest"

backup="$home/backups/hermes-plugins-$(date +%Y%m%d-%H%M%S)"
move_aside() {
  [ -e "$home/$1" ] || return 0
  mkdir -p "$(dirname "$backup/$1")"
  mv "$home/$1" "$backup/$1"
  echo "  moved aside: $1"
}

echo "Hermes home: $home"
case " $chosen " in *" accounts "*|*" desktop-extras "*) for rel in $replaced; do move_aside "$rel"; done ;; esac
for id in $chosen; do
  for folder in $(folders_for "$id"); do
    [ -f "$here/plugins/$folder/plugin.yaml" ] || { echo "Missing plugins/$folder - run this from a full clone." >&2; exit 1; }
    move_aside "plugins/$folder"
    mkdir -p "$(dirname "$home/plugins/$folder")"
    cp -R "$here/plugins/$folder" "$home/plugins/$folder"
    find "$home/plugins/$folder" -name __pycache__ -type d -prune -exec rm -rf {} +
    echo "  installed: plugins/$folder"

    if [ -d "$home/profiles" ]; then
      for prof in "$home/profiles"/*; do
        [ -d "$prof/plugins/$folder" ] || continue
        pname="$(basename "$prof")"
        move_aside "profiles/$pname/plugins/$folder"
        mkdir -p "$(dirname "$prof/plugins/$folder")"
        cp -R "$here/plugins/$folder" "$prof/plugins/$folder"
        find "$prof/plugins/$folder" -name __pycache__ -type d -prune -exec rm -rf {} +
        echo "  updated:   profiles/$pname/plugins/$folder"
      done
    fi
  done
done
[ -d "$backup" ] && echo "Earlier copies are in $backup"

echo
echo 'Next (see README, "Instructions for AI agents"):'
for id in $chosen; do echo "  hermes plugins enable $id"; done
case " $chosen " in *" netcrawler "*) echo "  hermes pm repair            # installs NetCrawler's Python packages" ;; esac
echo "  hermes gateway restart"
echo "Then restart Hermes Desktop and switch on the Desktop parts of Accounts and Desktop Extras under Capabilities -> Plugins."
