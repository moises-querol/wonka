"""Shell completion scripts for bash, zsh and fish, built from the CLI's parser.

Each script is static: it holds every command, action, flag and fixed value
the parser knows, so pressing Tab never starts Python. Each shell walks the
words typed so far to find the command they name, its "node", such as "" for
`wonka` or "db upgrade" for `wonka db upgrade`, skipping the value after a
flag that takes one, and stops at `--`, after which `wonka sandbox` takes a
command of its own.
"""

from __future__ import annotations

import argparse
import os
from collections.abc import Iterator
from dataclasses import dataclass
from pathlib import Path

SHELLS = ("bash", "zsh", "fish")


@dataclass(frozen=True)
class Flag:
    """An option of a command, under each of its names."""

    names: tuple[str, ...]
    summary: str
    takes_value: bool
    choices: tuple[str, ...]


@dataclass(frozen=True)
class Node:
    """A command, or the program itself at path (), with what follows it."""

    path: tuple[str, ...]
    flags: tuple[Flag, ...]
    # Subcommands, and the fixed values of a positional, with their summaries.
    words: tuple[tuple[str, str], ...]
    children: tuple[Node, ...]

    @property
    def key(self) -> str:
        return " ".join(self.path)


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
            flags.append(
                Flag(
                    names=tuple(action.option_strings),
                    summary=_summary(action),
                    takes_value=action.nargs != 0,
                    choices=tuple(str(choice) for choice in action.choices or ()),
                )
            )
        elif action.choices:
            words.extend((str(choice), _summary(action)) for choice in action.choices)
    return Node(tuple(path), tuple(flags), tuple(words), tuple(children))


def _nodes(root: Node) -> Iterator[Node]:
    yield root
    for child in root.children:
        yield from _nodes(child)


def _pattern(*parts: str) -> str:
    return '"' + ":".join(parts) + '"'


def _walk_cases(root: Node, descend: str, skip: str) -> list[str]:
    """The `case` arms, shared by bash and zsh, that find the node typed."""
    nodes = list(_nodes(root))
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
    arms = []
    if children:
        arms.append(f"            {'|'.join(children)}) {descend} ;;")
    if valued:
        arms.append(f"            {'|'.join(valued)}) {skip} ;;")
    return arms


def _bash(root: Node) -> str:
    value_arms = []
    free = []
    for node in _nodes(root):
        for flag in node.flags:
            for name in flag.names:
                if flag.choices:
                    value_arms.append(
                        f"        {_pattern(node.key, name)}) "
                        f'COMPREPLY=($(compgen -W "{" ".join(flag.choices)}" '
                        '-- "$cur")); return 0 ;;'
                    )
                elif flag.takes_value:
                    free.append(_pattern(node.key, name))
    if free:
        value_arms.append(f"        {'|'.join(free)}) return 0 ;;")
    node_arms = [
        f'        "{node.key}") '
        f'commands="{" ".join(word for word, _ in node.words)}"; '
        f'flags="{" ".join(name for flag in node.flags for name in flag.names)}" ;;'
        for node in _nodes(root)
    ]
    walk_arms = _walk_cases(root, 'node="${node:+$node }$word"', "skip=1")
    return "\n".join(
        [
            "# bash completion for wonka; load it with",
            '#   eval "$(wonka completion bash)"',
            "_wonka() {",
            '    local cur="${COMP_WORDS[COMP_CWORD]}"',
            '    local prev="${COMP_WORDS[COMP_CWORD-1]}"',
            '    local node="" word commands="" flags="" i skip=0',
            "    for ((i = 1; i < COMP_CWORD; i++)); do",
            '        word="${COMP_WORDS[i]}"',
            "        if ((skip)); then skip=0; continue; fi",
            "        [[ $word == -- ]] && return 0",
            '        case "$node:$word" in',
            *walk_arms,
            "        esac",
            "    done",
            '    case "$node:$prev" in',
            *value_arms,
            "    esac",
            '    case "$node" in',
            *node_arms,
            "    esac",
            "    if [[ $cur == -* ]]; then",
            '        COMPREPLY=($(compgen -W "$flags" -- "$cur"))',
            "    else",
            '        COMPREPLY=($(compgen -W "$commands" -- "$cur"))',
            "    fi",
            "}",
            "complete -o default -F _wonka wonka",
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
    value_arms = []
    free = []
    for node in _nodes(root):
        for flag in node.flags:
            for name in flag.names:
                if flag.choices:
                    value_arms.append(
                        f"        {_pattern(node.key, name)}) "
                        f"compadd -- {' '.join(flag.choices)}; return ;;"
                    )
                elif flag.takes_value:
                    free.append(_pattern(node.key, name))
    if free:
        value_arms.append(f"        {'|'.join(free)}) _files; return ;;")
    node_arms = []
    for node in _nodes(root):
        commands = " ".join(_zsh_item(word, summary) for word, summary in node.words)
        flags = " ".join(
            _zsh_item(name, flag.summary) for flag in node.flags for name in flag.names
        )
        node_arms.append(
            f'        "{node.key}") commands=({commands}); flags=({flags}) ;;'
        )
    walk_arms = _walk_cases(root, 'node="${node:+$node }$word"', "skip=1")
    return "\n".join(
        [
            "#compdef wonka",
            "# zsh completion for wonka; save it as _wonka in a folder on $fpath,",
            "# as `wonka completion zsh --install` does, or load it with",
            "#   source <(wonka completion zsh)",
            "_wonka() {",
            '    local node="" word cur="${words[CURRENT]}" prev="${words[CURRENT-1]}"',
            "    local -i i skip=0",
            "    local -a commands flags",
            "    for ((i = 2; i < CURRENT; i++)); do",
            '        word="${words[i]}"',
            "        if ((skip)); then skip=0; continue; fi",
            "        [[ $word == -- ]] && { _files; return; }",
            '        case "$node:$word" in',
            *walk_arms,
            "        esac",
            "    done",
            '    case "$node:$prev" in',
            *value_arms,
            "    esac",
            '    case "$node" in',
            *node_arms,
            "    esac",
            "    if [[ $cur == -* ]]; then",
            "        _describe -t options option flags",
            "    elif ((${#commands})); then",
            "        _describe -t commands command commands",
            "    else",
            "        _files",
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
        "complete -c wonka -e",
    ]
    for node in nodes:
        at = f"-n {_fish_quote(f'__wonka_at {_fish_quote(node.key)}')}"
        # Subcommands and fixed values are the only words taken: no files.
        only = " -f" if node.words else ""
        for word, summary in node.words:
            described = f" -d {_fish_quote(summary)}" if summary else ""
            lines.append(
                f"complete -c wonka {at}{only} -a {_fish_quote(word)}{described}"
            )
        for flag in node.flags:
            names = " ".join(
                f"-l {name[2:]}"
                if name.startswith("--")
                else f"-s {name[1:]}"
                if len(name) == 2
                else f"-o {name[1:]}"
                for name in flag.names
            )
            if flag.choices:
                value = f" -x -a {_fish_quote(' '.join(flag.choices))}"
            elif flag.takes_value:
                value = " -r"
            else:
                value = ""
            described = f" -d {_fish_quote(flag.summary)}" if flag.summary else ""
            lines.append(f"complete -c wonka {at} {names}{value}{described}")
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


def run(parser: argparse.ArgumentParser, args: argparse.Namespace) -> int:
    """Print the completion script of `args.shell`, or install it."""
    if args.install:
        print(install(parser, args.shell))
    else:
        print(script(parser, args.shell), end="")
    return 0
