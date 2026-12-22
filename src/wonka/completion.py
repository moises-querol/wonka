"""Shell completion scripts for bash, zsh and fish, built from the CLI's parser.

Each script is static: it holds every command, action, flag and fixed value
the parser knows, so pressing Tab never starts Python. Each shell walks the
words typed so far to find the command they name, its "node", such as "" for
`wonka` or "db upgrade" for `wonka db upgrade`, skipping the value after a
flag that takes one, and stops at `--`, after which `wonka sandbox` takes a
command of its own. A `CommandFlag`, such as `-p` for `plan`, leads to its
command's node as the command's name does.
"""

from __future__ import annotations

import argparse
import os
from collections.abc import Iterator
from dataclasses import dataclass
from pathlib import Path
from typing import Any, NoReturn

SHELLS = ("bash", "zsh", "fish")


class CommandFlag(argparse.Action):
    """A flag of the program that stands for one of its commands, such as `-p`.

    The CLI turns the flag into its command's name before parsing, so this
    action runs only when the flag comes anywhere but first, which it refuses.
    """

    def __init__(
        self, option_strings: list[str], dest: str, command: str, **kwargs: Any
    ) -> None:
        super().__init__(
            option_strings, dest, nargs=0, default=argparse.SUPPRESS, **kwargs
        )
        self.command = command

    def __call__(
        self,
        parser: argparse.ArgumentParser,
        namespace: argparse.Namespace,
        values: object,
        option_string: str | None = None,
    ) -> NoReturn:
        parser.error(
            f"{option_string} stands for `{self.command}` and comes first, on its own"
        )


@dataclass(frozen=True)
class Flag:
    """An option of a command, under each of its names."""

    names: tuple[str, ...]
    summary: str
    takes_value: bool
    choices: tuple[str, ...]
    # Its value is a local path, the only value that completes to files.
    path: bool
    # argparse accepts it more than once, so it stays on offer once typed.
    repeatable: bool


@dataclass(frozen=True)
class Node:
    """A command, or the program itself at path (), with what follows it."""

    path: tuple[str, ...]
    flags: tuple[Flag, ...]
    # Subcommands, and the fixed values of a positional, with their summaries.
    words: tuple[tuple[str, str], ...]
    children: tuple[Node, ...]
    # Each `CommandFlag` and the name of the child it leads to.
    aliases: tuple[tuple[str, str], ...] = ()

    @property
    def key(self) -> str:
        return " ".join(self.path)


_REPEATABLE = (
    argparse._AppendAction,
    argparse._AppendConstAction,
    argparse._CountAction,
    argparse._ExtendAction,
)


def _summary(action: argparse.Action) -> str:
    """The first line of an action's help, or "" without one."""
    if not action.help or action.help == argparse.SUPPRESS:
        return ""
    return " ".join(action.help.split())


def walk(parser: argparse.ArgumentParser, path: tuple[str, ...] = ()) -> Node:
    """The tree of commands, flags and values `parser` accepts."""
    flags: list[Flag] = []
    words: list[tuple[str, str]] = []
    children: list[Node] = []
    aliases: list[tuple[str, str]] = []
    for action in parser._actions:
        if isinstance(action, argparse._SubParsersAction):
            summaries = {
                choice.dest: _summary(choice) for choice in action._choices_actions
            }
            for name, subparser in action.choices.items():
                words.append((name, summaries.get(name, "")))
                children.append(walk(subparser, (*path, name)))
        elif action.option_strings:
            if action.help == argparse.SUPPRESS:
                continue
            if isinstance(action, CommandFlag):
                aliases.extend((name, action.command) for name in action.option_strings)
            flags.append(
                Flag(
                    names=tuple(action.option_strings),
                    summary=_summary(action),
                    takes_value=action.nargs != 0,
                    choices=tuple(str(choice) for choice in action.choices or ()),
                    path=action.metavar == "PATH",
                    repeatable=isinstance(action, _REPEATABLE),
                )
            )
        elif action.choices:
            words.extend((str(choice), _summary(action)) for choice in action.choices)
    return Node(
        tuple(path), tuple(flags), tuple(words), tuple(children), tuple(aliases)
    )


def _nodes(root: Node) -> Iterator[Node]:
    yield root
    for child in root.children:
        yield from _nodes(child)


def _pattern(*parts: str) -> str:
    return '"' + ":".join(parts) + '"'


def _arm(patterns: list[str], body: str, indent: int) -> list[str]:
    """One `case` arm for bash and zsh, or none without patterns."""
    return [f"{' ' * indent}{'|'.join(patterns)}) {body} ;;"] if patterns else []


def _walk_arms(root: Node) -> list[str]:
    """The arms, shared by bash and zsh, that find the node a word leads to.

    A flag given its value in the next word makes the walk skip that word;
    `--flag=value` is one word and skips nothing. A `CommandFlag` comes
    first, so its arms lead from the program itself to its command.
    """
    nodes = list(_nodes(root))
    aliases = [
        line
        for flag, command in root.aliases
        for line in _arm([_pattern(root.key, flag)], f'node="{command}"; used=" "', 12)
    ]
    children = [
        _pattern(node.key, child.path[-1]) for node in nodes for child in node.children
    ]
    valued = [
        _pattern(node.key, name)
        for node in nodes
        for flag in node.flags
        if flag.takes_value
        for name in flag.names
    ]
    return [
        *aliases,
        *_arm(children, 'node="${node:+$node }$word"; used=" "', 12),
        *_arm(valued, "skip=1", 12),
    ]


def _used_arms(root: Node) -> list[str]:
    """The arms that record a flag typed once, under all of its names."""
    return [
        line
        for node in _nodes(root)
        for flag in node.flags
        if not flag.repeatable
        for line in _arm(
            [_pattern(node.key, name) for name in flag.names],
            f'used+="{" ".join(flag.names)} "',
            12,
        )
    ]


def _value_arms(root: Node, choices: str, path: str, free: str) -> list[str]:
    """The arms that complete a flag's value: its choices, a path, or nothing.

    `choices` is a template with `{values}` in it.
    """
    nodes = list(_nodes(root))
    arms = [
        line
        for node in nodes
        for flag in node.flags
        if flag.choices
        for line in _arm(
            [_pattern(node.key, name) for name in flag.names],
            choices.format(values=" ".join(flag.choices)),
            8,
        )
    ]
    paths = [
        _pattern(node.key, name)
        for node in nodes
        for flag in node.flags
        if flag.path
        for name in flag.names
    ]
    others = [
        _pattern(node.key, name)
        for node in nodes
        for flag in node.flags
        if flag.takes_value and not flag.choices and not flag.path
        for name in flag.names
    ]
    return [*arms, *_arm(paths, path, 8), *_arm(others, free, 8)]


def _bash(root: Node) -> str:
    node_arms = [
        f'        "{node.key}") '
        f'commands="{" ".join(word for word, _ in node.words)}"; '
        f'flags="{" ".join(name for flag in node.flags for name in flag.names)}" ;;'
        for node in _nodes(root)
    ]
    return "\n".join(
        [
            "# bash completion for wonka; load it with",
            '#   eval "$(wonka completion bash)"',
            "_wonka() {",
            "    # bash splits words at the = and : of COMP_WORDBREAKS: rejoin them.",
            "    local -a typed=()",
            "    local i word last cword=0",
            "    for ((i = 1; i < ${#COMP_WORDS[@]}; i++)); do",
            '        word="${COMP_WORDS[i]}"',
            "        last=$((${#typed[@]} - 1))",
            "        if ((last >= 0)) &&",
            "            [[ $word == [=:]* || ${typed[last]} == *[=:] ]]; then",
            '            typed[last]+="$word"',
            "        else",
            '            typed+=("$word")',
            "        fi",
            "        ((i == COMP_CWORD)) && cword=$((${#typed[@]} - 1))",
            "    done",
            '    local cur="${typed[cword]}" prev="" node="" used=" " skip=0 inline=0',
            '    ((cword > 0)) && prev="${typed[cword - 1]}"',
            "    for ((i = 0; i < cword; i++)); do",
            '        word="${typed[i]}"',
            "        if ((skip)); then skip=0; continue; fi",
            "        if [[ $word == -- ]]; then",
            "            compopt -o default 2> /dev/null",
            "            COMPREPLY=()",
            "            return 0",
            "        fi",
            '        case "$node:${word%%=*}" in',
            *_used_arms(root),
            "        esac",
            '        case "$node:$word" in',
            *_walk_arms(root),
            "        esac",
            "    done",
            '    local flag="$prev"',
            "    if [[ $cur == -*=* ]]; then",
            '        flag="${cur%%=*}"',
            '        cur="${cur#*=}"',
            "        inline=1",
            "    fi",
            '    case "$node:$flag" in',
            *_value_arms(
                root,
                choices='COMPREPLY=($(compgen -W "{values}" -- "$cur")); return 0',
                path="compopt -o filenames 2> /dev/null; "
                'COMPREPLY=($(compgen -f -- "$cur")); return 0',
                free="return 0",
            ),
            "    esac",
            "    ((inline)) && return 0",
            '    local commands="" flags="" candidates="" name',
            '    case "$node" in',
            *node_arms,
            "    esac",
            "    if [[ $cur == -* ]]; then",
            "        for name in $flags; do",
            '            [[ $used == *" $name "* ]] || candidates+=" $name"',
            "        done",
            '        COMPREPLY=($(compgen -W "$candidates" -- "$cur"))',
            "    else",
            '        COMPREPLY=($(compgen -W "$commands" -- "$cur"))',
            "    fi",
            "}",
            "complete -F _wonka wonka",
            "",
        ]
    )


def _zsh_quote(text: str) -> str:
    return "'" + text.replace("'", "'\\''") + "'"


def _zsh_item(name: str, summary: str) -> str:
    """A `_describe` entry: the name, with its colons escaped, and its summary."""
    name = name.replace(":", "\\:")
    return _zsh_quote(f"{name}:{summary}" if summary else name)


def _zsh(root: Node) -> str:
    node_arms = []
    for node in _nodes(root):
        commands = " ".join(_zsh_item(word, summary) for word, summary in node.words)
        flags = " ".join(
            _zsh_item(name, flag.summary) for flag in node.flags for name in flag.names
        )
        node_arms.append(
            f'        "{node.key}") commands=({commands}); flags=({flags}) ;;'
        )
    return "\n".join(
        [
            "#compdef wonka",
            "# zsh completion for wonka; save it as _wonka in a folder on $fpath,",
            "# as `wonka completion zsh --install` does, or load it with",
            "#   source <(wonka completion zsh)",
            "_wonka() {",
            '    local node="" word used=" " cur="${words[CURRENT]}"',
            '    local prev="${words[CURRENT-1]}" flag item',
            "    local -i i skip=0 inline=0",
            "    local -a commands flags offered",
            "    for ((i = 2; i < CURRENT; i++)); do",
            '        word="${words[i]}"',
            "        if ((skip)); then skip=0; continue; fi",
            "        [[ $word == -- ]] && { _files; return; }",
            '        case "$node:${word%%=*}" in',
            *_used_arms(root),
            "        esac",
            '        case "$node:$word" in',
            *_walk_arms(root),
            "        esac",
            "    done",
            '    flag="$prev"',
            "    if [[ $cur == -*=* ]]; then",
            '        flag="${cur%%=*}"',
            '        cur="${cur#*=}"',
            "        compset -P '*='",
            "        inline=1",
            "    fi",
            '    case "$node:$flag" in',
            *_value_arms(
                root,
                choices="compadd -- {values}; return",
                path="_files; return",
                free="return 1",
            ),
            "    esac",
            "    ((inline)) && return 1",
            '    case "$node" in',
            *node_arms,
            "    esac",
            "    if [[ $cur == -* ]]; then",
            "        for item in $flags; do",
            '            [[ $used == *" ${item%%:*} "* ]] || offered+=("$item")',
            "        done",
            "        _describe -t options option offered",
            "    elif ((${#commands})); then",
            "        _describe -t commands command commands",
            "    else",
            "        return 1",
            "    fi",
            "}",
            "if [[ $zsh_eval_context[-1] == loadautofunc ]]; then",
            '    _wonka "$@"',
            "else",
            "    compdef _wonka wonka",
            "fi",
            "",
        ]
    )


def _fish_quote(text: str) -> str:
    return "'" + text.replace("\\", "\\\\").replace("'", "\\'") + "'"


def _fish_names(flag: Flag) -> str:
    return " ".join(
        f"-l {name[2:]}"
        if name.startswith("--")
        else f"-s {name[1:]}"
        if len(name) == 2
        else f"-o {name[1:]}"
        for name in flag.names
    )


def _fish(root: Node) -> str:
    nodes = list(_nodes(root))
    children = [
        _fish_quote(f"{node.key}:{child.path[-1]}")
        for node in nodes
        for child in node.children
    ]
    valued = [
        _fish_quote(f"{node.key}:{name}")
        for node in nodes
        for flag in node.flags
        if flag.takes_value
        for name in flag.names
    ]
    lines = [
        "# fish completion for wonka; load it with",
        "#   wonka completion fish | source",
        "function __wonka_node",
        "    set -l tokens (commandline -opc)",
        "    set -e tokens[1]",
        "    set -l node ''",
        "    set -l skip 0",
        "    for word in $tokens",
        "        if test $skip = 1",
        "            set skip 0",
        "            continue",
        "        end",
        "        if test $word = --",
        "            echo --",
        "            return",
        "        end",
        '        switch "$node:$word"',
    ]
    if children:
        lines += [
            f"            case {' '.join(children)}",
            '                set node (string trim -- "$node $word")',
        ]
    for flag, command in root.aliases:
        lines += [
            f"            case {_fish_quote(f'{root.key}:{flag}')}",
            f"                set node {_fish_quote(command)}",
        ]
    if valued:
        lines += [f"            case {' '.join(valued)}", "                set skip 1"]
    lines += [
        "        end",
        "    end",
        "    echo $node",
        "end",
        "function __wonka_at",
        "    set -l node (__wonka_node)",
        '    test "$node" = "$argv[1]"',
        "end",
        "# Whether the option named by argv[2..] is not given yet. argv[1] is 1",
        "# when it takes a value: given just before the cursor, it still is not,",
        "# as its value is the word being completed.",
        "function __wonka_unused",
        "    set -l takes $argv[1]",
        "    set -e argv[1]",
        "    set -l tokens (commandline -opc)",
        "    set -e tokens[1]",
        "    if test $takes = 1; and set -q tokens[1]",
        "        and contains -- $tokens[-1] $argv",
        "        set -e tokens[-1]",
        "    end",
        "    for token in $tokens",
        "        set -l name (string replace -r '=.*' '' -- $token)",
        "        contains -- $name $argv; and return 1",
        "    end",
        "    return 0",
        "end",
        "# The local paths that complete the word under the cursor, after any",
        "# `--flag=`, which fish puts back itself.",
        "function __wonka_paths",
        "    set -l word (commandline -ct)",
        "    __fish_complete_path (string replace -r -- '^-[^=]*=' '' $word)",
        "end",
        "complete -c wonka -e",
    ]
    for node in nodes:
        at = f"__wonka_at {_fish_quote(node.key)}"
        # Positionals are URLs, repositories and the like: never local files.
        lines.append(f"complete -c wonka -n {_fish_quote(at)} -f")
        for word, summary in node.words:
            described = f" -d {_fish_quote(summary)}" if summary else ""
            lines.append(
                f"complete -c wonka -n {_fish_quote(at)} -f "
                f"-a {_fish_quote(word)}{described}"
            )
        for flag in node.flags:
            names = _fish_names(flag)
            takes = int(flag.takes_value)
            once = f"; and __wonka_unused {takes} {' '.join(flag.names)}"
            when = at if flag.repeatable else at + once
            if flag.choices:
                value = f" -x -a {_fish_quote(' '.join(flag.choices))}"
            elif flag.path:
                # The node's -f turns files off, so list them by hand.
                value = " -x -a '(__wonka_paths)'"
            elif flag.takes_value:
                value = " -x"
            else:
                value = ""
            described = f" -d {_fish_quote(flag.summary)}" if flag.summary else ""
            lines.append(
                f"complete -c wonka -n {_fish_quote(when)} {names}{value}{described}"
            )
    return "\n".join([*lines, ""])


def script(parser: argparse.ArgumentParser, shell: str) -> str:
    """The completion script of `shell` for every command of `parser`."""
    root = walk(parser)
    if shell == "bash":
        return _bash(root)
    if shell == "zsh":
        return _zsh(root)
    if shell == "fish":
        return _fish(root)
    raise ValueError(f"No completion for shell {shell!r}; use one of {SHELLS}")


def login_shell() -> str | None:
    """The shell `$SHELL` names, if Wonka has a script for it."""
    name = Path(os.environ.get("SHELL", "")).name
    return name if name in SHELLS else None


def installed_path(shell: str) -> Path:
    """Where `shell` loads wonka's completion from, with no line that runs it.

    bash-completion loads `completions/wonka` the first time Tab follows
    `wonka`, and fish its `completions` folder. zsh autoloads `_wonka` from a
    folder on `$fpath`; `~/.zfunc` is the usual one, which `~/.zshrc` must add.
    """
    home = Path.home()
    if shell == "bash":
        data = os.environ.get("XDG_DATA_HOME") or str(home / ".local" / "share")
        return Path(data) / "bash-completion" / "completions" / "wonka"
    if shell == "fish":
        config = os.environ.get("XDG_CONFIG_HOME") or str(home / ".config")
        return Path(config) / "fish" / "completions" / "wonka.fish"
    return home / ".zfunc" / "_wonka"


def is_current(parser: argparse.ArgumentParser, shell: str) -> bool | None:
    """Whether the installed script matches this Wonka's; None when none is."""
    path = installed_path(shell)
    if not path.is_file():
        return None
    return path.read_text(encoding="utf-8") == script(parser, shell)


def _zsh_fpath_line() -> str:
    """The line ~/.zshrc lacks to load ~/.zfunc, or "" when it names it."""
    zshrc = Path(os.environ.get("ZDOTDIR") or Path.home()) / ".zshrc"
    if zshrc.is_file() and ".zfunc" in zshrc.read_text(encoding="utf-8"):
        return ""
    return " Add `fpath+=(~/.zfunc)` to ~/.zshrc, before compinit, to load it."


def install(parser: argparse.ArgumentParser, shell: str) -> str:
    """Write `shell`'s script where it loads from, and say what happened.

    Running it again after an upgrade rewrites a stale script.
    """
    path = installed_path(shell)
    hint = _zsh_fpath_line() if shell == "zsh" else ""
    if is_current(parser, shell):
        return f"Tab completion for {shell} in {path} is up to date.{hint}"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(script(parser, shell), encoding="utf-8")
    return f"Wrote Tab completion for {shell} to {path}; new shells load it.{hint}"


def refresh(parser: argparse.ArgumentParser) -> None:
    """Rewrite the login shell's installed script if it is stale.

    Every command calls this, so an upgrade that adds a command or flag needs
    no step of its own. It installs nothing where setup installed nothing.
    """
    shell = login_shell()
    if shell is not None and is_current(parser, shell) is False:
        installed_path(shell).write_text(script(parser, shell), encoding="utf-8")
