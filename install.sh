#!/bin/sh
# Builds and installs Claude Chooser and its ccs helper. Arguments go to app/install.py.
set -eu
cd "$(dirname "$0")"
command -v swift >/dev/null 2>&1 || { echo "Swift not found. Run: xcode-select --install" >&2; exit 1; }
command -v python3 >/dev/null 2>&1 || { echo "python3 not found. Run: xcode-select --install" >&2; exit 1; }
python3 app/install.py "$@"
case ":$PATH:" in *":$HOME/.local/bin:"*) ;; *) echo "Add ~/.local/bin to your PATH to use ccs from a shell." ;; esac
echo 'Optional: add  eval "$(ccs init zsh)"  to ~/.zshrc for ccs shell commands.'
echo 'Open Claude Chooser from ~/Applications.'
