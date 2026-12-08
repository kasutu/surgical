#!/bin/sh
# Install or update Surgical for your coding agents.
#
#   curl -fsSL https://raw.githubusercontent.com/kasutu/surgical/main/install.sh | sh
#   curl -fsSL https://raw.githubusercontent.com/kasutu/surgical/main/install.sh | sh -s -- codex --with-serena
#
# Arguments go to `surgical.py install`: agent names (claude, codex, gemini,
# cursor, copilot, devin) and --with-serena. With no agent names it installs
# into every agent it finds. SURGICAL_DIR sets where the clone lives.
set -eu

DIR="${SURGICAL_DIR:-$HOME/.local/share/surgical}"
REPO="https://github.com/kasutu/surgical"

command -v git >/dev/null 2>&1 || { echo "surgical: git is required" >&2; exit 1; }
command -v python3 >/dev/null 2>&1 || { echo "surgical: python3 is required" >&2; exit 1; }
python3 -c 'import sys; sys.exit(sys.version_info < (3, 10))' ||
    { echo "surgical: Python 3.10 or newer is required" >&2; exit 1; }

if [ -d "$DIR/.git" ]; then
    echo "surgical: updating $DIR"
    git -C "$DIR" pull --ff-only --quiet
else
    echo "surgical: cloning into $DIR"
    mkdir -p "$(dirname "$DIR")"
    git clone --quiet --depth 1 "$REPO" "$DIR"
fi

exec python3 "$DIR/scripts/surgical.py" install "$@"
