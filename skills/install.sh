#!/bin/sh
# Install Wonka's agent skills into the folders coding agents read skills from.
#
# The skills follow the open Agent Skills format (https://agentskills.io), so
# Claude Code, Codex, Gemini CLI, Kimi Code CLI, and other agents that read it
# can use them. Nothing but a POSIX shell is needed: run it from a clone, or
# without one, when it downloads the skills from GitHub with curl and tar:
#
#   sh skills/install.sh
#   curl -fsSL https://raw.githubusercontent.com/moises-querol/wonka/main/skills/install.sh | sh
#
# Options, after `sh -s --` when piped:
#   --target DIR   install into DIR instead of the default folders; repeatable
#   --ref REF      branch or tag to download when not run from a clone (main)
#
# Each skill it installs holds a marker file. It replaces only skills that
# carry the marker, leaves any other folder of the same name alone, and
# removes marked skills that Wonka no longer ships.
set -eu

REPOSITORY="moises-querol/wonka"
MARKER=".installed-by-wonka"
ref="main"
targets=""

usage() {
    sed -n '2,18p' "$0" 2> /dev/null | sed 's/^# \{0,1\}//'
}

while [ "$#" -gt 0 ]; do
    case "$1" in
        --target)
            [ "$#" -ge 2 ] || { echo "--target needs a folder." >&2; exit 2; }
            targets="$targets
$2"
            shift 2
            ;;
        --ref)
            [ "$#" -ge 2 ] || { echo "--ref needs a branch or tag." >&2; exit 2; }
            ref="$2"
            shift 2
            ;;
        -h | --help)
            usage
            exit 0
            ;;
        *)
            echo "Unknown option: $1" >&2
            exit 2
            ;;
    esac
done

# Claude Code reads ~/.claude/skills; Codex, Gemini CLI, and the other agents
# that share one folder read ~/.agents/skills.
if [ -z "$targets" ]; then
    targets="$HOME/.agents/skills
$HOME/.claude/skills"
fi

has_skills() {
    for found in "$1"/*/SKILL.md; do
        [ -f "$found" ] && return 0
    done
    return 1
}

source_dir=$(dirname "$0")
if ! has_skills "$source_dir"; then
    download=$(mktemp -d)
    trap 'rm -rf "$download"' EXIT
    echo "Downloading the skills of $REPOSITORY at $ref"
    curl -fsSL "https://codeload.github.com/$REPOSITORY/tar.gz/$ref" \
        | tar -xzf - -C "$download"
    source_dir=$(echo "$download"/*/skills)
    has_skills "$source_dir" || {
        echo "No skills found in $REPOSITORY at $ref." >&2
        exit 1
    }
fi

shipped=""
for skill in "$source_dir"/*/; do
    [ -f "$skill/SKILL.md" ] && shipped="$shipped $(basename "$skill")"
done

install_into() {
    target=$1
    mkdir -p "$target"
    for name in $shipped; do
        destination="$target/$name"
        if [ -e "$destination" ] && [ ! -f "$destination/$MARKER" ]; then
            echo "left alone: $destination, which Wonka did not install"
            continue
        fi
        verb="installed"
        [ -e "$destination" ] && verb="updated"
        rm -rf "$destination"
        cp -R "$source_dir/$name" "$destination"
        : > "$destination/$MARKER"
        echo "$verb: $destination"
    done
    for installed in "$target"/*/; do
        [ -f "$installed/$MARKER" ] || continue
        name=$(basename "$installed")
        case " $shipped " in
            *" $name "*) ;;
            *)
                rm -rf "$installed"
                echo "removed: $target/$name, which Wonka no longer ships"
                ;;
        esac
    done
}

echo "$targets" | while IFS= read -r target; do
    [ -n "$target" ] && install_into "$target"
done
