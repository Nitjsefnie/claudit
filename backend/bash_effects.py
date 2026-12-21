"""The scripts and files of a sed command, the destinations of a copy.

command_options refuses unknown flags so unmodelled commands name nothing
rather than a guessed path. Bounded shell words belong to bash_literals."""
from __future__ import annotations

from backend.bash_literals import ShellWord, _file_sink, command_options, literal_path
from backend.target_paths import copy_source_name, directory_spelling, join_child


def sed_parts(args: list[str]) -> tuple[list[str], list[str], bool]:
    modes = {"-" + c: 0 for c in "nErusz"}
    modes.update(dict.fromkeys(("--quiet", "--silent", "--regexp-extended", "--posix", "--unbuffered"), 0))
    modes.update(dict.fromkeys(("-e", "-f", "--expression", "--file"), 1))
    modes.update(dict.fromkeys(("-i", "--in-place"), 2))
    try:
        options, files = command_options(args, modes)
    except ValueError:
        return [], [], False
    scripts = [value for flag, value in options
               if flag in ("-e", "--expression") and value is not None]
    external = any(flag in ("-f", "--file") for flag, _ in options)
    if external:
        scripts.append(ShellWord("", literal=False))
    elif not scripts and files:
        scripts.append(files.pop(0))
    in_place = any(flag in ("-i", "--in-place") for flag, _ in options)
    return scripts, files, in_place


def _copy_parts(name: str, args: list[str]) -> tuple[dict[str, str | None], list[str], str | None]:
    modes = {"-" + c: 0 for c in "abcfHilLnprRsTuvDZ"}
    modes.update(dict.fromkeys(("--no-target-directory", "--force", "--verbose",
                               "--no-clobber", "--interactive", "--strip", "--compare"), 0))
    modes.update(dict.fromkeys(("--backup", "--update", "--preserve", "--reflink", "--sparse"), 2))
    modes.update(dict.fromkeys(("-t", "--target-directory", "-S", "--suffix", "--no-preserve"), 1))
    if name == "install":
        modes.update(dict.fromkeys(("-d", "--directory"), 0))
        modes.update(dict.fromkeys(("-o", "--owner", "-g", "--group", "-m", "--mode", "--strip-program"), 1))
    try:
        options, operands = command_options(args, modes)
    except ValueError:
        return {}, [], None
    flags = dict(options)
    if name == "install" and any(f in flags for f in ("-d", "--directory")):
        return flags, [], None
    directory = any(f in flags for f in ("-t", "--target-directory"))
    target = flags.get("-t", flags.get("--target-directory"))
    if directory:
        sources = operands
    elif len(operands) >= 2:
        *sources, target = operands
    else:
        return flags, [], None
    return flags, sources, target


def destination_paths(name: str, args: list[str], *, literal_only: bool = True,
                      base: str | None = "") -> list[str]:
    """cp/install/mv destinations; directory facts must be in the text."""
    flags, sources, target = _copy_parts(name, args)
    if target is None or not (literal_path(target) if literal_only else _file_sink(target)) or not sources:
        return []
    no_directory = any(f in flags for f in ("-T", "--no-target-directory"))
    directory = any(f in flags for f in ("-t", "--target-directory"))
    directory |= directory_spelling(target, base) or len(sources) > 1
    if not literal_only:
        paths: list[str] = [target]
    elif directory and not no_directory:
        paths = []
        for source in sources:
            if literal_path(source):
                child = copy_source_name(source, base)
                if child is not None:
                    paths.append(ShellWord(join_child(target, child, base)))
    else:
        paths = [target] if len(sources) == 1 and not directory else []
    return paths
