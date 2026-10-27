#!/usr/bin/env bash
# Set up a checkout of Wonka for development: check its dependencies, install
# the missing ones, then install the checkout's wonka command. Users install
# the published package instead, with `uv tool install wonka-factory`.
# Supports apt (Debian, Ubuntu), dnf (Fedora), and Homebrew. Distributions whose
# repositories lack gh, such as Amazon Linux 2023, need GitHub's CLI repository
# added first.
# `make install` runs this script.
set -euo pipefail

cd "$(dirname "${BASH_SOURCE[0]}")"

have() { command -v "$1" > /dev/null 2>&1; }

if [ "$(id -u)" -eq 0 ]; then
    SUDO=""
else
    SUDO="sudo"
fi

if have apt-get; then
    PM="apt"
elif have dnf; then
    PM="dnf"
elif have brew; then
    PM="brew"
else
    echo "No supported package manager found (apt, dnf, brew)." >&2
    echo "Install git, gh, make, curl, and uv by hand, then run: make install" >&2
    exit 1
fi

install_packages() {
    echo "Installing: $*"
    case "$PM" in
        apt)
            $SUDO apt-get update
            $SUDO apt-get install -y "$@"
            ;;
        dnf) $SUDO dnf install -y "$@" ;;
        brew) brew install "$@" ;;
    esac
}

# Command to check -> package that provides it.
missing=()
for tool in git gh make curl; do
    if have "$tool"; then
        echo "ok: $tool"
    else
        echo "missing: $tool"
        missing+=("$tool")
    fi
done
if [ "${#missing[@]}" -gt 0 ]; then
    install_packages "${missing[@]}"
fi

# uv also fetches a suitable Python (3.11+) when the system has none.
export PATH="$HOME/.local/bin:$PATH"
if have uv; then
    echo "ok: uv"
else
    echo "missing: uv"
    curl -LsSf https://astral.sh/uv/install.sh | sh
fi

uv tool install .
if [ ! -f .env ]; then
    cp .env.example .env
    echo "Created .env from .env.example; add your keys to it."
fi
if [ ! -f "$HOME/.wonka/config.toml" ]; then
    mkdir -p "$HOME/.wonka"
    cp config.example.toml "$HOME/.wonka/config.toml"
    echo "Created ~/.wonka/config.toml from config.example.toml."
fi

if ! have wonka; then
    uv tool update-shell || true
    echo
    echo "wonka was installed but is not on your PATH yet."
    echo "Open a new shell, or run: export PATH=\"\$HOME/.local/bin:\$PATH\""
fi

echo
echo "Done. Next: add keys and GH_TOKEN to .env, choose a model in ~/.wonka/config.toml, then run: wonka --help"
