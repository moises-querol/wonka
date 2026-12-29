# shellcheck shell=bash
# Helpers for the specs that run the whole script: a PATH holding only fake
# commands, each logging its arguments to $LOG.

INSTALL_SH="$SHELLSPEC_PROJECT_ROOT/install.sh"

# fake <name> [body]: put a command on the fake PATH.
fake() {
    printf '#!/bin/sh\necho "%s $*" >> "%s"\n%s\n' "$1" "$LOG" "${2:-}" > "$BIN/$1"
    chmod +x "$BIN/$1"
}

# new_machine <tool>...: a machine with these tools, uv, and an installed wonka
# that says whether its standard input is a terminal.
new_machine() {
    MACHINE="$(mktemp -d)"
    BIN="$MACHINE/bin"
    LOG="$MACHINE/log"
    mkdir "$BIN" "$MACHINE/tools"
    : > "$LOG"
    local name
    # Real commands the script needs besides the fakes.
    for name in bash dirname grep; do
        ln -s "$(command -v "$name")" "$BIN/$name"
    done
    fake id 'echo 1000'
    # shellcheck disable=SC2016
    fake sudo '"$@"'
    fake uv "[ \"\$1 \$2\" = 'tool dir' ] && echo '$MACHINE/tools'; exit 0"
    for name in "$@"; do
        fake "$name"
    done
    fake wonka '[ -t 0 ] && echo "wonka reads a terminal"; exit 0'
    mv "$BIN/wonka" "$MACHINE/tools/wonka"
}

remove_machine() { rm -rf "$MACHINE"; }

on_machine() { (cd "$MACHINE" && env -i PATH="$BIN" HOME="$MACHINE/home" "$@"); }

# Run install.sh as `curl ... | bash` does, from a folder with no checkout.
pipe_script() { on_machine "$BIN/bash" < "$INSTALL_SH"; }

# Run the script at $1 by its path, as `make install` does.
run_script() { on_machine "$BIN/bash" "$1" < /dev/null; }

# The logged calls that install Wonka, and those that run it.
installs() { grep "^uv tool install" "$LOG" || true; }
setups() { grep "^wonka" "$LOG" || true; }

# util-linux's script(1), which runs a command on a new terminal.
no_script_command() { ! script --version 2> /dev/null | grep -q util-linux; }
