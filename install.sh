#!/usr/bin/env bash
# Set up a checkout of Wonka for development: check its dependencies, install
# the missing ones, then install the checkout's wonka command and run
# `wonka setup`. Users install it with `uv tool install` instead, as the README
# shows.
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

if ! have wonka; then
    uv tool update-shell || true
    echo
    echo "wonka was installed but is not on your PATH yet."
    echo "Open a new shell, or run: export PATH=\"\$HOME/.local/bin:\$PATH\""
fi

echo
# By full path: a new install is on PATH only in a new shell.
if [ -t 0 ]; then
    # Setup asks whether to install Tab completion.
    "$(uv tool dir --bin)/wonka" setup || echo "Setup reported problems above; fix them and run: wonka setup"
else
    echo "Setup skipped: standard input is not a terminal. Run: wonka setup"
    # Without setup's question, install Tab completion for the login shell
    # unless WONKA_NO_COMPLETION is set.
    shell_name="$(basename "${SHELL:-}")"
    case "$shell_name" in
        bash | zsh | fish)
            if [ -z "${WONKA_NO_COMPLETION:-}" ]; then
                "$(uv tool dir --bin)/wonka" completion "$shell_name" --install ||
                    echo "Tab completion was not installed; run: wonka completion --help"
            fi
            ;;
    esac
fi
echo "Done. Next: wonka --help"
