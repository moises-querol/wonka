#!/usr/bin/env bash
# Install Wonka: check its dependencies, install the missing ones, then install
# the wonka command and run `wonka setup`.
# Piped from GitHub, it installs Wonka from GitHub:
#   curl -fsSL https://raw.githubusercontent.com/moises-querol/wonka/main/install.sh | bash
# Run from a checkout, as `make install` does, it installs that checkout.
# Run again, it upgrades Wonka.
# Supports apt (Debian, Ubuntu), dnf (Fedora), and Homebrew. Distributions whose
# repositories lack gh, such as Amazon Linux 2023, need GitHub's CLI repository
# added first.
set -euo pipefail

REPOSITORY="git+https://github.com/moises-querol/wonka"
# The package manager main finds: apt, dnf, brew, or empty.
PM=""

have() { command -v "$1" > /dev/null 2>&1; }

# The folder of the Wonka checkout this script is in, or nothing when it was
# piped to bash or copied out of one.
checkout() {
    local script="${BASH_SOURCE[0]:-}"
    [ -n "$script" ] && [ -f "$script" ] || return 0
    local folder
    folder="$(cd "$(dirname "$script")" && pwd)"
    if grep -qx 'name = "wonka-factory"' "$folder/pyproject.toml" 2> /dev/null; then
        echo "$folder"
    fi
}

package_manager() {
    if have apt-get; then
        echo apt
    elif have dnf; then
        echo dnf
    elif have brew; then
        echo brew
    fi
}

install_packages() {
    local sudo=""
    if [ "$(id -u)" -ne 0 ]; then
        sudo="sudo"
    fi
    echo "Installing: $*"
    case "$PM" in
        apt)
            $sudo apt-get update
            $sudo apt-get install -y "$@"
            ;;
        dnf) $sudo dnf install -y "$@" ;;
        brew) brew install "$@" ;;
        *)
            echo "No supported package manager found (apt, dnf, brew)." >&2
            echo "Install these by hand, then run this script again: $*" >&2
            exit 1
            ;;
    esac
}

# Check the commands Wonka needs and install the packages that provide the
# missing ones. A checkout also needs make.
install_dependencies() {
    local tools=(git gh curl podman pasta) missing=() tool
    if [ -n "$1" ]; then
        tools+=(make)
    fi
    for tool in "${tools[@]}"; do
        if have "$tool"; then
            echo "ok: $tool"
        elif [ "$tool" != pasta ]; then
            echo "missing: $tool"
            missing+=("$tool")
        elif [ "$PM" = brew ]; then
            # Homebrew has no passt; Podman's machine has pasta inside.
            echo "missing: pasta; the sandbox needs a Podman machine, which provides it: podman machine init && podman machine start"
        else
            echo "missing: pasta"
            missing+=(passt)
        fi
    done
    if [ "${#missing[@]}" -gt 0 ]; then
        install_packages "${missing[@]}"
    fi
}

# uv also fetches a suitable Python (3.11+) when the system has none.
install_uv() {
    export PATH="$HOME/.local/bin:$PATH"
    if have uv; then
        echo "ok: uv"
    else
        echo "missing: uv"
        curl -LsSf https://astral.sh/uv/install.sh | sh
    fi
}

# Install the checkout in $1, or Wonka from GitHub without one. --force
# replaces an installed wonka and --reinstall-package fetches its latest code,
# so running this again upgrades it.
install_wonka() {
    local source="$REPOSITORY"
    if [ -n "$1" ]; then
        cd "$1"
        source="."
    fi
    uv tool install --force --reinstall-package wonka-factory "$source"

    if ! have wonka; then
        uv tool update-shell || true
        echo
        echo "wonka was installed but is not on your PATH yet."
        echo "Open a new shell, or run: export PATH=\"\$HOME/.local/bin:\$PATH\""
    fi
}

# Whether `wonka setup` can ask its questions: on a terminal, or piped to bash
# from one.
terminal() {
    [ -t 0 ] || { [ -t 1 ] && (: < /dev/tty) 2> /dev/null; }
}

# Tab completion for the login shell, unless WONKA_NO_COMPLETION is set.
install_completion() {
    local shell_name
    shell_name="$(basename "${SHELL:-}")"
    [ -z "${WONKA_NO_COMPLETION:-}" ] || return 0
    case "$shell_name" in
        bash | zsh | fish)
            "$(uv tool dir --bin)/wonka" completion "$shell_name" --install ||
                echo "Tab completion was not installed; run: wonka completion --help"
            ;;
    esac
}

# By full path: a new install is on PATH only in a new shell.
run_setup() {
    if terminal; then
        # Setup asks whether to install Tab completion.
        "$(uv tool dir --bin)/wonka" setup < /dev/tty ||
            echo "Setup reported problems above; fix them and run: wonka setup"
    else
        echo "Setup skipped: standard input is not a terminal. Run: wonka setup"
        install_completion
    fi
}

main() {
    local folder
    folder="$(checkout)"
    PM="$(package_manager)"
    install_dependencies "$folder"
    install_uv
    install_wonka "$folder"
    echo
    run_setup
    echo "Done. Next: wonka --help"
}

# Piped to bash, the script runs only once bash has read all of it, so no
# command it runs reads the rest of it from standard input.
main
