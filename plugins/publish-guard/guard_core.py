"""Pure logic for publish-guard: recognise publishing commands and find secrets and personal details.

No Hermes imports and no subprocesses here (see ``gitscan.py``), so all of it is testable on its own.
Nothing in this module returns a secret or a private value: findings carry masked excerpts only.
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import ipaddress
import json
import math
import re
import shlex
import tempfile
from dataclasses import dataclass, field
from fnmatch import fnmatch
from pathlib import Path, PurePosixPath

from . import shell_split

BLOCK = "block"    # never published unless the user allows that exact finding
REVIEW = "review"  # the user is asked in Hermes's approval prompt
UNALLOWABLE = frozenset({"incomplete", "unscannable"})  # an allow must never cover what was not looked at

# ── shell parsing ────────────────────────────────────────────────────────────


def words_of(segment: str) -> list[str]:
    try:
        return shlex.split(segment, posix=True)
    except ValueError:
        return segment.split()


def normalized(text: str) -> str:
    """Quotes, escapes and string-joining removed, lower-cased: for matching through `al""low` tricks."""
    return re.sub(r"[\"'`\\^+]|\$\{?\w*\}?", "", str(text or "")).casefold()


_WRAPPERS_WITH_VALUES = {
    "sudo": {"-u", "-g", "-h", "-p", "-c", "-r", "-t", "-C", "-D", "-U"},
    "doas": {"-u", "-C"},
    "env": {"-u", "-C", "-S", "--unset", "--chdir", "--split-string"},
    "nice": {"-n", "--adjustment"},
    "ionice": {"-c", "-n", "-p"},
    "stdbuf": {"-i", "-o", "-e"},
    "timeout": {"-s", "-k", "--signal", "--kill-after"},
    "xargs": {"-a", "-d", "-E", "-I", "-L", "-n", "-P", "-s", "--arg-file", "--delimiter", "--max-args",
              "--max-procs", "--replace"},
    "time": {"-f", "-o", "--format", "--output"},
    "nohup": set(), "command": set(), "exec": set(), "builtin": set(), "chronic": set(), "caffeinate": set(),
    "watch": {"-n", "-d", "--interval"},
}
_KEYWORDS = {"then", "do", "else", "elif", "if", "while", "until", "!", "time", "{", "}", "begin", "try"}


def strip_prefix(words: list[str]) -> tuple[list[str], dict[str, str]]:
    """Drop VAR=value assignments, wrappers (sudo -u x, timeout 60, nice -n 5 ...) and shell keywords.
    Returns the remaining words (first one lower-cased, path and .exe stripped) and the assignments."""
    out, env = list(words), {}
    changed = True
    while out and changed:
        changed = False
        head = out[0]
        if re.match(r"^[A-Za-z_][A-Za-z0-9_]*=", head):
            key, value = head.split("=", 1)
            env[key] = value
            out.pop(0)
            changed = True
            continue
        name = re.split(r"[\\/]", head)[-1].lower().removesuffix(".exe")
        if name in _KEYWORDS:
            out.pop(0)
            changed = True
            continue
        if name in _WRAPPERS_WITH_VALUES:
            out.pop(0)
            takes = _WRAPPERS_WITH_VALUES[name]
            while out and out[0].startswith("-"):
                flag = out.pop(0)
                if flag in takes and "=" not in flag and out:
                    out.pop(0)
            if name == "timeout" and out and re.match(r"^\d+(\.\d+)?[smhd]?$", out[0]):
                out.pop(0)
            if name == "env":
                while out and re.match(r"^[A-Za-z_][A-Za-z0-9_]*=", out[0]):
                    key, value = out.pop(0).split("=", 1)
                    env[key] = value
            changed = True
    if out:
        out[0] = re.split(r"[\\/]", out[0])[-1].lower().removesuffix(".exe")
    return out, env


# Tools that run another command: what follows their own options is looked at instead.
_RUNNERS = {
    ("uv", "run"): {"--with", "--with-editable", "--with-requirements", "--python", "-p", "--extra", "--group",
                    "--env-file", "--directory", "--project", "--index", "--default-index", "--package"},
    ("uv", "tool", "run"): {"--from", "--with", "--python", "-p", "--index"},
    ("uvx",): {"--from", "--with", "--python", "-p", "--index"},
    ("pipx", "run"): {"--spec", "--python", "--pip-args", "--with"},
    ("poetry", "run"): set(), ("pdm", "run"): {"-p"}, ("hatch", "run"): set(), ("rye", "run"): set(),
    ("pipenv", "run"): set(), ("conda", "run"): {"-n", "--name", "-p", "--prefix"},
    ("npx",): {"-p", "--package", "-w", "--workspace"}, ("bunx",): {"-p", "--package"}, ("pnpx",): set(),
    ("pnpm", "dlx"): {"--package"}, ("yarn", "dlx"): {"-p", "--package"}, ("pnpm", "exec"): set(),
    ("yarn", "exec"): set(), ("npm", "exec"): {"-p", "--package"}, ("bundle", "exec"): set(),
}


def unwrap_runner(words: list[str]) -> list[str]:
    """`uv run --with x twine upload f` -> `twine upload f`; other commands come back unchanged."""
    for size in (3, 2, 1):
        takes = _RUNNERS.get(tuple(w.lower() for w in words[:size])) if len(words) >= size else None
        if takes is None:
            continue
        rest = list(words[size:])
        while rest and rest[0].startswith("-"):
            flag = rest.pop(0)
            if flag in ("-m", "--module"):
                return ["python", "-m"] + rest
            if flag in takes and rest:
                rest.pop(0)
        if rest:
            rest[0] = re.split(r"[\\/]", rest[0])[-1].lower().removesuffix(".exe").split("@", 1)[0] or rest[0].lower()
        return rest
    return words


_SHELLS = {"bash", "sh", "zsh", "dash", "ksh", "fish", "git-bash", "busybox"}
_POWERSHELLS = {"pwsh", "powershell", "powershell_ise"}
_PS_VALUE_FLAGS = {"-executionpolicy", "-ep", "-ex", "-file", "-f", "-workingdirectory", "-wd", "-windowstyle", "-w",
                   "-configurationname", "-outputformat", "-of", "-inputformat", "-if", "-version", "-v",
                   "-psconsolefile", "-settingsfile", "-custompipename"}


def inner_command(words: list[str]) -> tuple[str | None, str | None]:
    """(command string, script path) handed to another shell, if any."""
    if not words:
        return None, None
    head = words[0]
    if head in _SHELLS or head == "wsl":
        rest = words[1:]
        for i, word in enumerate(rest):
            if word.startswith("-") and not word.startswith("--") and word.endswith("c"):
                return " ".join(rest[i + 1:]) or None, None
            if word in ("-e", "--exec") and head == "wsl":
                return " ".join(rest[i + 1:]) or None, None
            if not word.startswith("-"):
                if head == "wsl":
                    return " ".join(rest[i:]), None
                return None, word  # `bash deploy.sh`
        return None, None
    if head in _POWERSHELLS:
        rest = words[1:]
        i = 0
        while i < len(rest):
            word = rest[i]
            lower = word.lower()
            if lower.startswith("-"):
                if "-command".startswith(lower) and len(lower) >= 2 and lower not in ("-", "-e"):
                    return " ".join(rest[i + 1:]) or None, None
                if lower in ("-e", "-ec") or ("-encodedcommand".startswith(lower) and len(lower) >= 3):
                    try:
                        return base64.b64decode(rest[i + 1]).decode("utf-16-le", "replace"), None
                    except Exception:  # noqa: BLE001
                        return None, None
                if lower in ("-file", "-f") and i + 1 < len(rest):
                    return None, rest[i + 1]
                if lower in _PS_VALUE_FLAGS:
                    i += 2
                    continue
                i += 1
                continue
            return " ".join(rest[i:]), None  # positional command: `powershell "git push"`
        return None, None
    if head == "cmd":
        for i, word in enumerate(words[1:], start=1):
            if word.lower() in ("/c", "/k", "/r"):
                return " ".join(words[i + 1:]) or None, None
    if head in ("start-process", "saps", "start") and len(words) > 1:
        return " ".join(w for w in words[1:] if not w.startswith("-")), None
    if re.search(r"\.(sh|bash|ps1|bat|cmd)$", head) or head.startswith("./"):
        return None, words[0]
    return None, None


# ── publishing actions ───────────────────────────────────────────────────────


@dataclass
class PublishAction:
    kind: str                       # git-push | git-alias | gh-repo-create | gh-visibility | files | package | stdin
    command: str
    directory: str = ""
    files: list[str] = field(default_factory=list)  # files whose content is sent
    text: str = ""                  # text sent along (notes, bodies, field values)
    public: bool = False
    pushes_history: bool = False
    remote: str = ""                # push destination: remote name or URL ("" = default remote)
    refspecs: list[str] = field(default_factory=list)
    full_history: bool = False      # --mirror/--all, unknown destination, or making a repo public
    with_tags: bool = False
    git_dir: str = ""
    alias: str = ""                 # git subcommand to resolve as an alias at check time
    package_tool: str = ""          # npm | cargo | python | gem | dotnet
    reason: str = ""                # for stdin / unscannable actions
    commits_first: bool = False     # the same command line makes a commit before this push
    pending: "PendingCommit | None" = None  # what that commit will hold, when it can be told beforehand
    secrets_only: bool = False      # site deploys: keys and credential files matter, personal details do not


@dataclass
class PendingCommit:
    """A commit made earlier in the same command line as the push: it does not exist yet when the push is checked."""

    paths: list[str] = field(default_factory=list)  # from `git add`, relative to directory; "" = everything
    tracked: bool = False           # commit -a / add -u: every changed tracked file
    forced: bool = False            # add -f: ignored files too
    message: str = ""
    message_files: list[str] = field(default_factory=list)
    directory: str = ""


_GIT_BUILTINS = set("""
add am annotate apply archive bisect blame branch bundle cat-file check-attr check-ignore checkout cherry cherry-pick
citool clean clone commit commit-graph config count-objects credential describe diff diff-files diff-index diff-tree
difftool fetch filter-branch format-patch fsck gc grep gui hash-object help init instaweb log ls-files ls-remote
ls-tree maintenance merge merge-base mergetool mv name-rev notes pull range-diff rebase reflog remote repack replace
request-pull reset restore rev-list rev-parse revert rm shortlog show show-branch show-ref sparse-checkout stash
status submodule switch symbolic-ref tag update-index update-ref var verify-commit verify-tag version whatchanged
worktree write-tree lfs subtree send-pack http-push push flow absorb filter-repo
""".split())
_PUSH_VALUE_OPTS = {"-o", "--push-option", "--repo", "--receive-pack", "--exec", "--signed", "--force-with-lease",
                    "--recurse-submodules"}
_UPLOAD_HOSTS = re.compile(r"api\.github\.com|uploads\.github\.com|gist\.github|github\.com/api|gitlab\.[\w.]+/api|"
                           r"api\.bitbucket\.org|codeberg\.org/api|gitea\.[\w.]+/api|registry\.npmjs|upload\.pypi",
                           re.IGNORECASE)


def _option_values(words: list[str], *names: str) -> list[str]:
    """Values of these options, written `-b x`, `--body x`, `--body=x`, or attached as in `-bx` and `-b=x`."""
    out = []
    for i, word in enumerate(words):
        for name in names:
            if word == name and i + 1 < len(words):
                out.append(words[i + 1])
            elif word.startswith(name + "=") and name.startswith("--"):
                out.append(word.split("=", 1)[1])
            elif len(name) == 2 and name[0] == "-" and len(word) > 2 and word.startswith(name) and name != "--":
                out.append(word[2:].removeprefix("="))
    return out


def _positional(words: list[str], value_options: set[str]) -> list[str]:
    out, skip = [], False
    for word in words:
        if skip:
            skip = False
            continue
        if word in value_options:
            skip = True
            continue
        if word.startswith("-") and word != "-":
            continue
        out.append(word)
    return out


def join_path(base: str, path: str) -> str:
    path = (path or "").strip().strip("'\"")
    if not path or path == "-":
        return base
    if re.match(r"^([A-Za-z]:[\\/]|[\\/]|~)", path):
        return path
    return f"{base.rstrip('/\\\\')}/{path}" if base else path


_GIT_MAKES_COMMITS = {"commit", "am", "cherry-pick", "commit-tree", "fast-import"}
# git subcommands that leave the working files and the commit's author as they are.
_GIT_HARMLESS = {"status", "diff", "log", "show", "branch", "remote", "fetch", "rev-parse", "tag", "init", "ls-files",
                 "describe", "blame", "push", "config", "add", "stage", "commit", "rm", "mv", "shortlog", "reflog"}
# Commands that leave the files alone, so what is on disk now is what a later `git commit` in the line takes.
_HARMLESS = {"cd", "pushd", "popd", "echo", "printf", "true", ":", "set", "export", "ls", "pwd", "cat", "head", "tail",
             "grep", "test", "[", "sleep", "date", "which", "wc", "set-location", "sl", "chdir", "write-host",
             "write-output", "fi", "done", "}"}


@dataclass
class _Line:
    """What earlier commands of the same line did that later ones depend on."""

    aliases: dict[str, str] = field(default_factory=dict)
    written: dict[str, str] = field(default_factory=dict)  # files a heredoc in this line writes: path -> text
    commits: bool = False
    unclear: bool = False           # something ran that may change files or the commit's author
    checkable: bool = False         # nothing unclear ran before the commit: its content can be checked now
    pending: PendingCommit | None = None

    def ready(self) -> PendingCommit | None:
        return self.pending if self.commits and self.checkable else None


def parse_publish_actions(command: str, _depth: int = 0, read_script=None, _line: _Line | None = None,
                          _cwd: str = "") -> list[PublishAction]:
    """Every publishing step in a shell command, with the directory each runs in (after any `cd`).

    ``read_script(path)`` returns a file's text, so `./deploy.sh`, `bash x.sh`, `npm run release` and
    `make release` are looked into.
    """
    return _parse_segments(shell_split.split(command), _depth, read_script, _line or _Line(), _cwd)


def _parse_segments(found: list, depth: int, read_script, line: _Line, cwd: str) -> list[PublishAction]:
    actions: list[PublishAction] = []
    folders: list[str] = []  # the folder to go back to when a ( subshell ) ends
    previous = None
    for seg in found:
        if seg.kind == "(":
            folders.append(cwd)
            continue
        if seg.kind == ")":
            cwd = folders.pop() if folders else cwd
            continue
        if seg.nested and depth < 6:
            actions += _parse_segments(seg.nested, depth + 1, read_script, line, cwd)
        if seg.outputs:
            line.unclear = True
            if seg.stdin is not None:
                for target in seg.outputs:
                    line.written[join_path(cwd, target)] = seg.stdin
        words, env = strip_prefix(words_of(seg.text.strip("{} \t")))
        if any(name.startswith(("GIT_AUTHOR", "GIT_COMMITTER", "GIT_CONFIG")) for name in env) or (
                words[:1] == ["export"] and "GIT_" in seg.text):
            line.unclear = True
        words = unwrap_runner(words)
        before, previous = previous, (seg, words)
        if not words:
            continue
        head = words[0]
        nested = _handed_on(words, seg, before, cwd, read_script, line) if depth < 6 else None
        if nested is not None:
            line.unclear = True
            actions += parse_publish_actions(nested, depth + 1, read_script, line, cwd)
            continue
        if head in ("cd", "pushd", "set-location", "sl", "chdir"):
            target = [w for w in words[1:] if not w.startswith("-") and w.lower() != "/d"]
            if target:
                cwd = join_path(cwd, target[-1])
            continue
        if head == "git":
            actions += _parse_git(words, seg, cwd, env, line, depth, read_script)
            continue
        if head == "gh":
            line.unclear = True  # gh pr checkout, gh release download ...
            actions += _parse_gh(words, seg, cwd)
            continue
        if head not in _HARMLESS:
            line.unclear = True
        if head in ("curl", "wget", "http", "https", "invoke-restmethod", "irm", "invoke-webrequest", "iwr"):
            action = _parse_http(words, seg, cwd)
        else:
            action = _parse_package(words, seg.text, cwd) or _parse_deploy(words, seg.text, cwd)
        if action:
            actions.append(action)
    return actions


def _handed_on(words: list[str], seg, before, cwd: str, read_script, line: _Line) -> str | None:
    """Text this command runs as commands: another shell's, a script's, an npm script's or a make target's."""
    def read(path: str) -> str | None:
        full = join_path(cwd, path)
        if full in line.written:
            return line.written[full]
        return read_script(full) if read_script is not None else None

    head = words[0]
    inner, script = inner_command(words)
    if inner:
        return inner
    if script:
        return read(script)
    if head in _SHELLS | _POWERSHELLS:
        if seg.stdin is not None:
            return seg.stdin  # bash <<EOF
        if before and before[0].piped and before[1][:1] and before[1][0] in ("echo", "printf", "write-output"):
            return "\n".join(before[1][1:])  # piped output from echo/printf into a shell
        if before and before[0].piped and before[1][:1] == ["cat"] and len(before[1]) == 2:
            return read(before[1][1])
    if head in ("source", ".", "&") and len(words) > 1:
        return read(words[1])
    if head in ("npm", "pnpm", "yarn", "bun"):
        return _package_script(words, read)
    if head in ("make", "gmake", "just"):
        return _make_recipe(words, read)
    return None


def _package_script(words: list[str], read) -> str | None:
    plain = [w for w in words[1:] if not w.startswith("-")]
    if plain[:1] in (["run"], ["run-script"]):
        plain = plain[1:]
    elif words[0] == "npm" and plain[:1] not in (["start"], ["test"]):
        return None
    if not plain:
        return None
    try:
        scripts = json.loads(read("package.json") or "{}").get("scripts") or {}
    except (ValueError, AttributeError):
        return None
    steps = [scripts.get(name) for name in (f"pre{plain[0]}", plain[0], f"post{plain[0]}")]
    return "\n".join(str(step) for step in steps if step) or None


def _make_recipe(words: list[str], read) -> str | None:
    files = ("justfile", "Justfile") if words[0] == "just" else ("GNUmakefile", "makefile", "Makefile")
    named = _option_values(words, "-f", "--file", "--makefile", "--justfile")
    text = next((t for t in (read(name) for name in (named or files)) if t), None)
    if not text:
        return None
    rules: dict[str, tuple[list[str], list[str]]] = {}
    current = None
    for row in text.splitlines():
        rule = re.match(r"^([\w./-]+)[^:=]*:(?!=)\s*([^#]*)", row)
        if row[:1] in ("\t", " ") and current is not None:
            current.append(row.strip().lstrip("@-+"))
        elif rule:
            current = []
            rules.setdefault(rule.group(1), (rule.group(2).split(), current))
    wanted = [w for w in _positional(words[1:], {"-f", "--file", "--makefile", "--justfile", "-C", "-j"}) if "=" not in w]
    todo, done, out = wanted or list(rules)[:1], set(), []
    while todo:
        name = todo.pop()
        if name in rules and name not in done:
            done.add(name)
            todo += rules[name][0]
            out += rules[name][1]
    return "\n".join(out) or None


def _stdin_text(seg) -> str | None:
    """What a heredoc feeds the command, when it can be read from the command itself."""
    return seg.stdin if seg.stdin is not None and not seg.stdin_expands else None


def _nested_text(seg) -> str:
    """Text inside $( ): the usual `-m "$(cat <<'EOF' ... EOF)"` commit message or release note."""
    out, todo = [], list(seg.nested)
    while todo:
        item = todo.pop()
        out += [t for t in (item.text, item.stdin) if t]
        todo += item.nested
    return "\n".join(out)


def _parse_git(words, seg, cwd, env, line, depth, read_script) -> list[PublishAction]:
    segment, aliases = seg.text, line.aliases
    rest, directory, git_dir = words[1:], cwd, env.get("GIT_DIR", "")
    if env.get("GIT_WORK_TREE"):
        directory = join_path(cwd, env["GIT_WORK_TREE"])
    while rest and rest[0].startswith("-"):
        opt = rest.pop(0)
        if "=" in opt and opt.startswith("--"):
            opt, value = opt.split("=", 1)
            rest.insert(0, value)
        if opt in ("-C", "-c", "--git-dir", "--work-tree", "--namespace", "--exec-path", "--config-env") and rest:
            value = rest.pop(0)
            if opt == "-C":
                directory = join_path(directory, value)
            elif opt == "--git-dir":
                git_dir = join_path(directory, value)
            elif opt == "--work-tree":
                directory = join_path(directory, value)
            elif opt == "-c" and value.lower().startswith("alias.") and "=" in value:
                name, target = value[6:].split("=", 1)
                aliases[name.lower()] = target
    if not rest:
        return []
    sub = rest[0].lower()
    if sub == "config" and len(rest) >= 3 and rest[1].lower().startswith("alias."):
        aliases[rest[1][6:].lower()] = " ".join(rest[2:])
        return []
    if sub in aliases and depth < 4:
        target = aliases[sub]
        text = target[1:] if target.startswith("!") else "git " + target + " " + " ".join(rest[1:])
        found = parse_publish_actions(text, depth + 1, read_script, line, directory)
        for action in found:
            action.git_dir = action.git_dir or git_dir
        return found
    if sub not in _GIT_HARMLESS and not (sub in ("checkout", "switch") and {"-b", "-c", "-B", "-C"} & set(rest)) \
            or sub == "config" and any(w.lower().startswith(("user.", "author.", "committer.")) for w in rest):
        line.unclear = True
    if sub in ("add", "stage"):
        _note_add(line, rest[1:], directory)
        return []
    if sub in _GIT_MAKES_COMMITS:
        _note_commit(line, sub, rest[1:], seg, directory)
        return []
    if sub == "push":
        args = rest[1:]
        dry = False
        positional, skip = [], False
        for i, word in enumerate(args):
            if skip:
                skip = False
                continue
            if word in _PUSH_VALUE_OPTS and "=" not in word and i + 1 < len(args) and word in ("-o", "--push-option",
                                                                                                "--repo",
                                                                                                "--receive-pack",
                                                                                                "--exec"):
                skip = True
                continue
            if word in ("-n", "--dry-run"):
                dry = True
                continue
            if word.startswith("-"):
                continue
            positional.append(word)
        if dry:
            return []
        repo_opt = _option_values(args, "--repo")
        remote = (repo_opt[0] if repo_opt else (positional[0] if positional else ""))
        refspecs = positional[1:] if positional and not repo_opt else positional
        full = any(w in args for w in ("--mirror", "--all", "--branches"))
        tags = any(w in args for w in ("--tags", "--follow-tags", "--mirror")) or any(
            r.startswith(("refs/tags/", "+refs/tags/")) for r in refspecs)
        return [PublishAction("git-push", segment, directory, pushes_history=True, remote=remote,
                              refspecs=refspecs, full_history=full, with_tags=tags, git_dir=git_dir,
                              commits_first=line.commits, pending=line.ready())]
    if sub in ("send-pack", "http-push") or rest[:2] in (["lfs", "push"], ["subtree", "push"]):
        return [PublishAction("git-push", segment, directory, pushes_history=True, full_history=True,
                              git_dir=git_dir, with_tags=True, commits_first=line.commits)]
    if sub == "submodule" and "foreach" in rest:
        inner = " ".join(rest[rest.index("foreach") + 1:])
        if parse_publish_actions(inner.lstrip("-").strip(), depth + 1, read_script) or re.search(r"\bpush\b", inner):
            return [PublishAction("stdin", segment, directory, reason=(
                "pushes inside `git submodule foreach` cannot be checked one repository at a time; push each "
                "submodule separately (cd into it and run git push)"))]
        return []
    if sub not in _GIT_BUILTINS:
        return [PublishAction("git-alias", segment, directory, alias=sub, git_dir=git_dir,
                              refspecs=rest[1:], commits_first=line.commits,
                              pending=line.ready())]
    return []


def _note_add(line: _Line, args: list[str], directory: str) -> None:
    pending = line.pending = line.pending or PendingCommit(directory=directory)
    if pending.directory != directory:
        line.unclear = True
    flags = [w for w in args if w.startswith("-") and w != "--"]
    paths = [w for w in args if not w.startswith("-")]
    pending.forced |= any(w in ("-f", "--force") for w in flags)
    if any(w in ("-u", "--update") for w in flags):
        pending.tracked = True
    elif any(w.startswith("--pathspec-from-file") or w in ("-p", "--patch", "-i", "-e") for w in flags):
        line.unclear = True
    elif any(w in ("-A", "--all", "--no-ignore-removal") for w in flags) and not paths:
        pending.paths.append("")
    pending.paths += paths


def _note_commit(line: _Line, sub: str, args: list[str], seg, directory: str) -> None:
    if sub != "commit" or line.commits:
        line.commits, line.checkable = True, False  # one ordinary commit can be checked beforehand; anything else cannot
        return
    line.commits = True
    if line.pending is None:
        line.pending = PendingCommit(directory=directory)
    pending = line.pending
    if pending.directory != directory:
        line.unclear = True
    pending.message = "\n".join(_option_values(args, "--message") + _short_values(args, "m")) + "\n" + _nested_text(seg)
    for path in _option_values(args, "-F", "--file"):
        if path == "-" and _stdin_text(seg) is not None:
            pending.message += "\n" + seg.stdin
        elif path == "-":
            line.unclear = True
        else:
            pending.message_files.append(path)
    pending.tracked |= any(w == "--all" or re.match(r"^-[a-zA-Z]*a", w) for w in args)
    if any(w in ("-p", "--patch", "--interactive", "-C", "-c") or w.startswith(("--reuse", "--reedit", "--author"))
           for w in args):
        line.unclear = True
    pending.paths += _positional(args, {"-m", "--message", "-F", "--file", "--author", "--date", "-t", "--template",
                                        "--trailer", "--cleanup", "--fixup", "--squash", "-am", "-sm", "-asm"})
    line.checkable = not line.unclear


def _short_values(args: list[str], letter: str) -> list[str]:
    """Values of a short option that may end a cluster: `-m x`, `-am x`, `-mx`."""
    out = []
    for i, word in enumerate(args):
        match = re.match(rf"^-[a-zA-Z]*?{letter}(.*)$", word, re.DOTALL)
        if match and not word.startswith("--"):
            if match.group(1):
                out.append(match.group(1))
            elif i + 1 < len(args):
                out.append(args[i + 1])
    return out


def _parse_gh(words, seg, cwd) -> list[PublishAction]:
    segment = seg.text
    words = _without_repo_option(words)
    sub = [w.lower() for w in words[1:3]] + ["", ""]
    group, verb, rest = sub[0], sub[1], words[3:]
    if (group, verb) == ("repo", "create"):
        source = _option_values(words, "--source", "-s")
        public = "--public" in words
        directory = join_path(cwd, source[0]) if source else cwd
        text = " ".join(_option_values(words, "--description", "-d"))
        if source and ("--push" in words or public):
            return [PublishAction("gh-repo-create", segment, directory, public=public, text=text,
                                  pushes_history=True, full_history=True, with_tags=True)]
        return [PublishAction("gh-repo-create", segment, directory, public=public, text=text)]
    if (group, verb) == ("repo", "edit"):
        if any(v.lower() == "public" for v in _option_values(words, "--visibility")):
            return [PublishAction("gh-visibility", segment, cwd, public=True, pushes_history=True, full_history=True,
                                  with_tags=True)]
        text = " ".join(_option_values(words, "--description", "-d"))
        return [PublishAction("files", segment, cwd, text=text)] if text else []
    if group == "release" and verb in ("create", "upload", "edit"):
        value_opts = {"--notes", "-n", "--title", "-t", "--notes-file", "-F", "--target",
                      "--discussion-category", "--notes-start-tag", "--tag"}
        files = [f.split("#", 1)[0] for f in _positional(rest, value_opts)][1:]
        text = " ".join(_option_values(words, "--notes", "-n", "--title", "-t"))
        return _with_body_files(PublishAction("files", segment, cwd, files=files, text=text),
                                _option_values(words, "--notes-file", "-F"), seg)
    if group == "gist" and verb in ("create", "edit", "new"):
        files = _positional(rest, {"--desc", "-d", "--filename", "-f", "--remove", "-r", "--add", "-a"}
                            if verb == "edit" else {"--desc", "-d", "--filename", "-f"})
        if verb == "edit":
            files = files[1:] + _option_values(words, "--add", "-a")  # the first word is the gist's id
            if not files:
                return []
        public = "--public" in words or "-p" in words
        action = PublishAction("files", segment, cwd, files=[f for f in files if f != "-"], public=public,
                               text=" ".join(_option_values(words, "--desc", "-d")))
        if not files or "-" in files:
            stdin = _stdin_text(seg)
            if stdin is None:
                return [PublishAction("stdin", segment, cwd, public=public, reason="the gist content comes from a "
                                      "pipe or stdin, which publish-guard cannot see; save it to a file and pass "
                                      "the file")]
            action.text += "\n" + stdin
        return [action]
    if group in ("issue", "pr") and verb in ("create", "comment", "edit", "review", "new", "close", "reopen", "merge"):
        names = ("--comment", "-c") if verb in ("close", "reopen") else ("--body", "-b", "--title", "-t", "--subject")
        text = " ".join(_option_values(words, *names))
        if verb == "review":  # -c is a flag here
            text = " ".join(_option_values(words, "--body", "-b"))
        return _with_body_files(PublishAction("files", segment, cwd, text=text),
                                _option_values(words, "--body-file", "-F"), seg)
    if group == "api":
        methods = [m.upper() for m in _option_values(words, "-X", "--method")]
        fields_raw = _option_values(words, "-f", "--raw-field")
        fields = _option_values(words, "-F", "--field")
        inputs = _option_values(words, "--input")
        if not (fields_raw or fields or inputs or any(m in ("POST", "PUT", "PATCH") for m in methods)):
            return []
        files = [v.split("=", 1)[-1][1:] for v in fields if v.split("=", 1)[-1].startswith("@")] + inputs
        text = " ".join([v.split("=", 1)[-1] for v in fields_raw]
                        + [v.split("=", 1)[-1] for v in fields if not v.split("=", 1)[-1].startswith("@")])
        action = PublishAction("files", segment, cwd, files=[f for f in files if f != "-"], text=text)
        if "-" in files:
            if _stdin_text(seg) is None:
                return [PublishAction("stdin", segment, cwd, reason="`gh api` reads content from stdin, which "
                                      "publish-guard cannot see; pass a file instead")]
            action.text += "\n" + seg.stdin
        return _with_nested(action, seg)
    return []


def _without_repo_option(words: list[str]) -> list[str]:
    """`gh pr -R o/r create` and `gh pr create -R o/r` are the same command."""
    out, skip = [], False
    for word in words:
        if skip:
            skip = False
        elif word in ("-R", "--repo"):
            skip = True
        elif not word.startswith("--repo=") and not re.match(r"^-R.", word):
            out.append(word)
    return out


def _with_nested(action: PublishAction, seg) -> list[PublishAction]:
    """`--body "$(cat notes.md)"`: the text or the file it comes from is part of what is sent."""
    if "$()" in action.text:
        action.text += "\n" + _nested_text(seg)
        todo = list(seg.nested)
        while todo:
            item = todo.pop()
            todo += item.nested
            words = words_of(item.text)
            if words[:1] in (["cat"], ["head"], ["tail"], ["type"], ["get-content"]):
                action.files += [w for w in words[1:] if not w.startswith("-") and not w.isdigit()]
    return [action]


def _with_body_files(action: PublishAction, body_files: list[str], seg) -> list[PublishAction]:
    for path in body_files:
        if path != "-":
            action.files.append(path)
        elif _stdin_text(seg) is not None:
            action.text += "\n" + seg.stdin
        else:
            return [PublishAction("stdin", action.command, action.directory, reason="the text comes from stdin, "
                                  "which publish-guard cannot see; write it to a file and pass the file")]
    return _with_nested(action, seg)


_CURL_TAKES = "AbcCdDeEFhHKmoPQrtTuUwxXyYz"  # curl's short options that take a value


def _split_curl_clusters(words: list[str]) -> list[str]:
    """`-sSd@x` -> `-s -S -d @x`, `-XPOST` -> `-X POST`."""
    out = words[:1]
    for word in words[1:]:
        if not re.match(r"^-[a-zA-Z#]", word) or len(word) == 2:
            out.append(word)
            continue
        for i, letter in enumerate(word[1:], start=1):
            out.append("-" + letter)
            if letter in _CURL_TAKES:
                if word[i + 1:]:
                    out.append(word[i + 1:])
                break
    return out


def _parse_http(words, seg, cwd) -> PublishAction | None:
    if not any(_UPLOAD_HOSTS.search(w) for w in words):
        return None
    segment = seg.text
    if words[0] == "curl":
        words = _split_curl_clusters(words)
        body = ("-d", "--data", "--data-ascii", "--data-raw", "--data-binary", "--data-urlencode", "--json", "-F",
                "--form", "--form-string")
        upload = ("-T", "--upload-file")
    elif words[0] in ("wget", "http", "https"):
        body, upload = ("--post-data", "--body-data", "--raw"), ("--post-file", "--body-file")
    else:
        words = [w.lower() if re.match(r"^-[A-Za-z]+$", w) else w for w in words]
        body, upload = ("-body", "-form"), ("-infile",)
    values, files = _option_values(words, *body), _option_values(words, *upload)
    if words[0] in ("http", "https"):  # httpie: key=value, key:=json, key@file, key=@file
        for word in words[1:]:
            item = re.match(r"^[\w.\[\]-]+(:?=@?|@)(.*)$", word, re.DOTALL)
            if item and "@" in item.group(1):
                files.append(item.group(2))
            elif item:
                values.append(item.group(2))
    if not values and not files:
        return None
    texts = []
    for value in values:
        # @file, name=@file, name@file (--data-urlencode) and name=<file send a file; the rest is text.
        source = re.match(r"^(?:[\w.\[\]-]*=?)[@<](.+)$", value, re.DOTALL)
        if source and "\n" not in value:
            files.append(source.group(1).split(";", 1)[0].strip('"'))
        else:
            texts.append(value)
    action = PublishAction("files", segment, cwd, files=[f for f in files if f not in ("-", ".", "")],
                           text="\n".join(texts))
    if len(action.files) != len(files):
        if _stdin_text(seg) is None:
            return PublishAction("stdin", segment, cwd, reason="the upload reads stdin, which publish-guard cannot "
                                 "see; save the content to a file and pass the file")
        action.text += "\n" + seg.stdin
    return _with_nested(action, seg)[0]


def _parse_package(words, segment, cwd) -> PublishAction | None:
    head, rest = words[0], words[1:]
    if head in ("python", "python3", "py") and "-m" in rest and rest.index("-m") + 1 < len(rest):
        rest = rest[rest.index("-m") + 1:]
        return _parse_package([rest[0].lower()] + rest[1:], segment, cwd)
    plain = [w.lower() for w in rest if not w.startswith(("-", "+"))]
    if "--dry-run" in rest or "--dryrun" in rest:
        return None

    def package(tool: str, files: list[str] | None = None) -> PublishAction:
        return PublishAction("package", segment, cwd, public=True, package_tool=tool, files=files or [])

    if head in ("npm", "pnpm", "yarn", "bun") and "publish" in plain:
        return package("npm")
    if head in ("lerna", "changeset", "@changesets/cli", "changesets") and "publish" in plain:
        return package("npm")
    if head in ("semantic-release", "np", "release-it"):
        return package("npm")
    if head == "cargo" and "publish" in plain:
        return package("cargo")
    if head == "twine" and "upload" in plain:
        options = {"-r", "--repository", "--repository-url", "-u", "--username", "-p", "--password", "-c", "--comment",
                   "-i", "--identity", "--sign-with", "--config-file", "--cert", "--client-cert"}
        return package("python", [w for w in _positional(rest, options) if w.lower() != "upload"])
    if head in ("poetry", "flit", "hatch", "uv", "pdm", "maturin") and "publish" in plain:
        return package("python")
    if head == "gem" and "push" in plain:
        return package("gem", [w for w in rest if w.endswith(".gem")])
    if head in ("dotnet", "nuget") and "push" in plain:
        return package("dotnet", [w for w in rest if w.endswith((".nupkg", ".snupkg"))])
    if head in ("vsce", "@vscode/vsce", "ovsx") and "publish" in plain:
        return package("vsix", _option_values(rest, "-i", "--packagePath")
                       + [w for w in rest if w.endswith(".vsix")])
    if head in ("hf", "huggingface-cli") and plain[:1] in (["upload"], ["upload-large-folder"]):
        options = {"--repo-type", "--revision", "--include", "--exclude", "--delete", "--commit-message",
                   "--commit-description", "--token", "--every", "--num-workers"}
        paths = _positional(rest, options)[2:3] or ["."]
        return PublishAction("package", segment, cwd, public="--private" not in rest, package_tool="folder", files=paths,
                             text=" ".join(_option_values(rest, "--commit-message", "--commit-description")))
    return None


def _parse_deploy(words, segment, cwd) -> PublishAction | None:
    """Commands that upload a folder to a web host. Only keys and credential files are looked for in it."""
    head, rest = words[0], words[1:]
    folder = None
    if head == "vercel":
        plain = _positional(rest, {"-t", "--token", "-S", "--scope", "-A", "--local-config", "-Q", "--global-config",
                                   "-e", "--env", "-b", "--build-env", "-m", "--meta", "--regions", "--target"})
        if plain[:1] == ["deploy"] or not plain or re.search(r"[./\\]", plain[0]):
            folder = next((w for w in plain if w != "deploy"), "")
        if any(w in rest for w in ("--version", "--help", "-h", "-v", "--prebuilt")):
            folder = ".vercel/output" if "--prebuilt" in rest else None
    elif head in ("netlify", "ntl") and rest[:1] == ["deploy"]:
        folder = (_option_values(rest, "--dir", "-d") or [""])[0]
    elif head == "wrangler" and rest[:1] and rest[0] in ("deploy", "publish", "pages") and "--dry-run" not in rest:
        if rest[0] != "pages" or rest[1:2] in (["deploy"], ["publish"]):
            folder = (_positional(rest[2:], {"--project-name", "--branch", "--commit-message"}) or [""])[0] \
                if rest[0] == "pages" else ""
    elif head == "firebase" and rest[:1] == ["deploy"]:
        folder = ""
    elif head == "surge":
        folder = (_positional(rest, {"-d", "--domain", "-p", "--project"}) or [""])[0]
    elif head == "gh-pages":
        folder = (_option_values(rest, "-d", "--dist") or [""])[0]
    elif head in ("docker", "podman") and rest[:1] == ["push"] and "--help" not in rest:
        return PublishAction("package", segment, cwd, public=True, package_tool="folder", files=["."], secrets_only=True)
    elif head in ("rsync", "scp") and "--dry-run" not in rest and "-n" not in rest:
        opts = {"-e", "--rsh", "--exclude", "--include", "--filter", "--chmod", "--chown", "--port",
                "-i", "-P", "-F", "-o", "-c", "-l", "-S", "-J"}
        pos = _positional(rest, opts)
        if len(pos) >= 2 and re.match(r"^(?:[\w.-]+@)?[A-Za-z0-9][A-Za-z0-9.-]+:", pos[-1]):
            local_srcs = [p for p in pos[:-1] if not re.match(r"^(?:[\w.-]+@)?[A-Za-z0-9][A-Za-z0-9.-]+:", p)]
            if local_srcs:
                return PublishAction("package", segment, cwd, package_tool="folder", files=local_srcs[:1], secrets_only=True)
    if folder is None:
        return None
    return PublishAction("package", segment, cwd, package_tool="folder", files=[folder or "."], secrets_only=True)


# ── what counts as a finding ─────────────────────────────────────────────────


@dataclass(frozen=True)
class Finding:
    level: str      # BLOCK | REVIEW
    kind: str
    where: str      # "path/file.py:12 (commit 1a2b3c4)", "commit 1a2b3c4 author", "text sent with the command"
    detail: str     # what was found, never the value itself
    excerpt: str = ""   # masked line
    value_key: str = ""  # keyed hash of the raw value: a different value always gets a different id

    @property
    def id(self) -> str:
        """Short id the user can allow. Stable when a line moves; different for a different value."""
        place = re.sub(r"[:\s].*$", "", self.where)
        basis = f"{self.kind}|{place}|{self.value_key}|{_norm(self.excerpt or self.detail)}"
        return hashlib.sha256(basis.encode("utf-8")).hexdigest()[:10]


def _norm(text: str) -> str:
    return re.sub(r"\s+", " ", text).strip().lower()


CREDENTIAL_FILES = re.compile(
    r"(^|/)(\.env(\.[\w.-]+)?|auth\.json|credentials\.json|\.npmrc|\.pypirc|\.netrc|_netrc|\.git-credentials|"
    r"id_(rsa|dsa|ecdsa|ed25519)|[\w.-]+\.(pem|key|p12|pfx|keystore|jks|ppk|kdbx|ovpn)|"
    r"state\.db(-wal|-shm)?|keys\.json|secrets?\.(json|ya?ml|toml)|service[-_]account[\w.-]*\.json)$",
    re.IGNORECASE)
_SAFE_CREDENTIAL_NAMES = re.compile(r"(\.env\.(example|sample|template|dist|defaults?)|example[\w.-]*)$", re.I)
CONFIG_EXT = re.compile(r"\.(env|json|ya?ml|toml|ini|cfg|conf|properties|xml|plist|txt|md|sh|bash|ps1|bat|cmd)$|"
                        r"(^|/)\.?env[\w.-]*$|(^|/)dockerfile$|(^|/)\.(npmrc|pypirc|netrc)$", re.IGNORECASE)
_PRIVATE_IP = re.compile(r"(?<![\d.])(10\.\d{1,3}\.\d{1,3}\.\d{1,3}|192\.168\.\d{1,3}\.\d{1,3}|"
                         r"172\.(1[6-9]|2\d|3[01])\.\d{1,3}\.\d{1,3})(?![\d.])")
NOREPLY = re.compile(r"noreply|no-reply|example\.(com|org|net)|localhost|\.local$|\.invalid$|\.test$", re.I)
_PRIVATE_KEY = re.compile(r"-----BEGIN (?:[A-Z0-9]+ )*PRIVATE KEY(?: BLOCK)?-----")
_PLACEHOLDER = re.compile(r"your|example|sample|xxx|placeholder|changeme|change[-_]me|replace|dummy|fake|test|"
                          r"todo|redacted|\*\*\*|<[^>]*>|\$\{|\$\(|\{\{|%\(|^\$[A-Z_]|^\.\.\.$|^null$|^none$|"
                          r"^(sk|pk|ghp|xox[bp])[-_]?\.\.\.|^[x.*-]+$", re.IGNORECASE)
_ASSIGN = re.compile(
    r"(?i)([\w.\-\[\]\"']*?(?:api[_-]?key|apikey|secret|token|passw(?:or)?d|passwd|pwd|client[_-]?secret|"
    r"access[_-]?key|private[_-]?key|auth[_-]?key|bearer|credential)[\w.\-\]\"']*)\s*(?::=|=>|[:=])\s*"
    r"[rbuf]?([\"'`])([^\"'`\s]{12,})\2")
_CONFIG_ASSIGN = re.compile(
    r"(?i)([\w.\-\[\]\"']*?(?:api[_-]?key|apikey|secret|token|passw(?:or)?d|passwd|pwd|client[_-]?secret|"
    r"access[_-]?key|private[_-]?key|auth[_-]?key|bearer|credential)[\w.\-\]\"']*)\s*[:=]\s*"
    r"([^\s\"'`#,;{}()\[\]]{12,})")
_VENDOR_TOKENS = re.compile(
    r"(?<![A-Za-z0-9_-])("
    r"github_pat_[A-Za-z0-9_]{22,}|"
    r"gh[pousr]_[A-Za-z0-9]{24,}|"
    r"sk-ant-[A-Za-z0-9_-]{20,}|"
    r"sk-or-v1-[A-Za-z0-9]{32,}|"
    r"sk-proj-[A-Za-z0-9_-]{24,}|"
    r"AIzaSy[A-Za-z0-9_-]{30,}|"
    r"AKIA[0-9A-Z]{16}|"
    r"xox[baprs]-[A-Za-z0-9-]{20,}|"
    r"glpat-[A-Za-z0-9_-]{20,}|"
    r"(?:sk|rk)_live_[A-Za-z0-9]{20,}|"
    r"whsec_[A-Za-z0-9]{24,}|"
    r"npm_[A-Za-z0-9]{30,}|"
    r"pypi-AgEI[A-Za-z0-9_-]{30,}|"
    r"hf_[A-Za-z0-9]{24,}|"
    r"sbp_[a-f0-9]{36,}"
    r")(?![A-Za-z0-9_-])"
)
_ENV_VALUE = re.compile(r"(?:[:=]\s*)([\"']?)([^\"'\s#]+)\1")


def entropy(value: str) -> float:
    counts = {}
    for ch in value:
        counts[ch] = counts.get(ch, 0) + 1
    return -sum(c / len(value) * math.log2(c / len(value)) for c in counts.values()) if value else 0.0


def is_credential_file(path: str) -> bool:
    name = path.replace("\\", "/").rstrip("\t ")
    return bool(CREDENTIAL_FILES.search(name)) and not _SAFE_CREDENTIAL_NAMES.search(name)


@dataclass
class Profile:
    """What is private on this PC. Secret values are kept in memory and only ever compared."""

    secret_values: dict[str, str] = field(default_factory=dict)  # value -> name of the setting it came from
    emails: set[str] = field(default_factory=set)
    home_names: set[str] = field(default_factory=set)
    hostnames: set[str] = field(default_factory=set)
    labels: set[str] = field(default_factory=set)
    ignore_paths: tuple[str, ...] = ()
    salt: bytes = b"publish-guard"

    def path_ignored(self, path: str) -> bool:
        if not path or not self.ignore_paths:
            return False
        norm = path.replace("\\", "/").lstrip("./")
        return any(fnmatch(norm, pat) or fnmatch(PurePosixPath(norm).name, pat) for pat in self.ignore_paths)

    def __post_init__(self):
        values = sorted((v for v in self.secret_values if len(v) >= 8), key=len, reverse=True)
        self._secret_re = re.compile("|".join(re.escape(v) for v in values)) if values else None
        names = sorted({n for n in self.home_names if n}, key=len, reverse=True)
        self._home_re = re.compile(
            r"(?:[A-Za-z]:[\\/]{1,2}|/[a-z]/|/mnt/[a-z]/|/)(?:Users|home|Documents and Settings)[\\/]{1,2}("
            + "|".join(re.escape(n) for n in names) + r")(?=[\\/\s\"'`:;,)]|$)",
            re.IGNORECASE) if names else None
        words = sorted({w for w in self.labels | self.hostnames if len(w) >= 4}, key=len, reverse=True)
        self._word_re = re.compile(r"(?<![A-Za-z0-9])(" + "|".join(re.escape(w) for w in words) + r")(?![A-Za-z0-9])",
                                   re.IGNORECASE) if words else None
        emails = sorted({e for e in self.emails if e and "@" in e}, key=len, reverse=True)
        self._email_re = re.compile("|".join(re.escape(e) for e in emails), re.IGNORECASE) if emails else None
        self._hosts_lower = {h.lower() for h in self.hostnames}
        self._emails_lower = {e.lower() for e in emails}

    def key(self, raw: str) -> str:
        return hmac.new(self.salt, raw.encode("utf-8", "replace"), hashlib.sha256).hexdigest()[:12]


def mask(value: str) -> str:
    value = str(value)
    return (value[:2] + "…") if len(value) > 4 else "…"


def scrub(text: str, profile: Profile, redact=None) -> str:
    """A line safe to show the model: known secrets, private names, emails and account paths masked."""
    out = text[:2000]
    if profile._secret_re is not None:
        out = profile._secret_re.sub(lambda m: f"«{profile.secret_values.get(m.group(0), 'secret')}»", out)
    if redact is not None:
        try:
            out = redact(out)
        except Exception:  # noqa: BLE001
            out = re.sub(r"[A-Za-z0-9_\-]{20,}", "…", out)
    out = _PRIVATE_KEY.sub("-----BEGIN … PRIVATE KEY-----", out)
    out = _VENDOR_TOKENS.sub(lambda m: f"{m.group(1)[:6]}…«redacted»", out)
    out = _ASSIGN.sub(lambda m: f"{m.group(1)}=«…»", out)
    out = _CONFIG_ASSIGN.sub(lambda m: f"{m.group(1)}=«…»" if _looks_random(m.group(2)) else m.group(0), out)
    if profile._email_re is not None:
        out = profile._email_re.sub(lambda m: mask(m.group(0).split("@")[0]) + "@…", out)
    if profile._home_re is not None:
        out = profile._home_re.sub(lambda m: m.group(0)[: m.start(1) - m.start(0)] + mask(m.group(1)), out)
    if profile._word_re is not None:
        out = profile._word_re.sub(lambda m: mask(m.group(1)), out)
    out = " ".join(out.split())
    return out if len(out) <= 160 else out[:157] + "…"


def _windows(line: str, size: int = 4000, overlap: int = 512):
    if len(line) <= size:
        yield line
        return
    start = 0
    while start < len(line):
        yield line[start:start + size]
        start += size - overlap


def scan_text(text: str, where_prefix: str, profile: Profile, redact=None, path: str = "") -> list[Finding]:
    findings: list[Finding] = []
    config_like = bool(CONFIG_EXT.search(path or ""))
    ignored = profile.path_ignored(path)
    for index, line in enumerate((text or "").splitlines()):
        if line.strip():
            where = f"{where_prefix}:{index + 1}" if where_prefix else f"line {index + 1}"
            hits = scan_line(line, where, profile, redact, config_like)
            if ignored:
                # Real .env secrets are ALWAYS blocked even in ignored fixture/doc paths.
                hits = [f for f in hits if f.kind == "env-secret"]
            findings.extend(hits)
    return findings


def scan_line(line: str, where: str, profile: Profile, redact=None, config_like: bool = False) -> list[Finding]:
    found: list[Finding] = []
    excerpt = None

    def show():
        nonlocal excerpt
        if excerpt is None:
            excerpt = scrub(line, profile, redact)
        return excerpt

    # 1. A real secret from this PC, compared by exact value over the whole line.
    if profile._secret_re is not None:
        match = profile._secret_re.search(line)
        if match:
            name = profile.secret_values.get(match.group(0), "a secret")
            found.append(Finding(BLOCK, "env-secret", where, f"the value of {name} from your Hermes .env", show(),
                                 profile.key(match.group(0))))
    secret_found = bool(found)
    for window in _windows(line):
        if secret_found:
            break
        if _PRIVATE_KEY.search(window):
            found.append(Finding(BLOCK, "secret", where, "a private key", show(), profile.key(window.strip())))
            secret_found = True
            break
        # 1b. Recognised vendor token prefixes (GitHub, Anthropic, OpenRouter, AWS, Slack, Stripe, HF, npm, PyPI...).
        for match in _VENDOR_TOKENS.finditer(window):
            matched = match.group(1)
            if not _PLACEHOLDER.search(matched):
                found.append(Finding(BLOCK, "secret", where, "a provider API key or access token",
                                     show(), profile.key(matched)))
                secret_found = True
                break
        if secret_found:
            break
        # 2. Credential-named variables assigned a random-looking literal (source files included).
        for match in _ASSIGN.finditer(window):
            value = match.group(3)
            if _looks_random(value):
                found.append(Finding(BLOCK, "secret", where, f"a hard-coded {match.group(1).strip('\"\'')[:30]}",
                                     show(), profile.key(value)))
                secret_found = True
                break
        if not secret_found and config_like:
            for match in _CONFIG_ASSIGN.finditer(window):
                value = match.group(2)
                if _looks_random(value):
                    found.append(Finding(BLOCK, "secret", where, f"a hard-coded {match.group(1).strip('\"\'')[:30]}",
                                         show(), profile.key(value)))
                    secret_found = True
                    break
        if secret_found:
            break
        # 3. Anything Hermes's own redactor recognises.
        if redact is not None:
            try:
                redacted = redact(window, code_file=not config_like)
            except TypeError:
                redacted = redact(window)
            except Exception:  # noqa: BLE001
                redacted = window
            if redacted != window and not _only_placeholders(window, config_like):
                found.append(Finding(BLOCK, "secret", where, "looks like an API key, token or password", show(),
                                     profile.key(window.strip())))
                secret_found = True
    # 4. Personal details.
    head = line[:20000]
    if profile._home_re is not None:
        match = profile._home_re.search(head)
        if match:
            found.append(Finding(BLOCK, "personal-path", where, "a path inside your user folder (shows your account "
                                 "name)", show(), profile.key(match.group(0).lower())))
    if profile._email_re is not None:
        match = profile._email_re.search(head)
        if match:
            found.append(Finding(BLOCK, "personal-email", where, "your email address", show(),
                                 profile.key(match.group(0).lower())))
    if profile._word_re is not None:
        match = profile._word_re.search(head)
        if match:
            word = match.group(1).lower()
            kind = "hostname" if word in profile._hosts_lower else "label"
            found.append(Finding(BLOCK, kind, where, "your computer's name" if kind == "hostname"
                                 else f"one of your private names ({mask(word)})", show(), profile.key(word)))
    for match in _PRIVATE_IP.finditer(head):
        try:
            if ipaddress.ip_address(match.group(1)).is_private:
                found.append(Finding(REVIEW, "private-ip", where, "an address on your home or office network", show(),
                                     profile.key(match.group(1))))
                break
        except ValueError:
            continue
    return found


def _looks_random(value: str) -> bool:
    """A literal that could be a real credential: not a placeholder, not a setting or variable name."""
    if _PLACEHOLDER.search(value) or entropy(value) < 3.3:
        return False
    if re.fullmatch(r"[A-Z][A-Z0-9_]*", value) or re.fullmatch(r"[a-z][a-z_.\-]*", value):
        return False  # NANOGPT_IMAGE_API_KEY, some.config-name
    if re.fullmatch(r"[\w.\-]+(/[\w.\-]+)+/?", value) or value.startswith(("http://", "https://")):
        return False  # paths and URLs
    has_digit = any(c.isdigit() for c in value)
    mixed_case = any(c.islower() for c in value) and any(c.isupper() for c in value)
    return has_digit or mixed_case


def _only_placeholders(line: str, config_like: bool) -> bool:
    """True for template lines like `OPENAI_API_KEY=your-key-here` or `TOKEN=${TOKEN}`."""
    if not config_like:
        return False
    values = [m.group(2) for m in _ENV_VALUE.finditer(line)]
    return bool(values) and all(_PLACEHOLDER.search(v) or len(v) < 8 for v in values)


def check_author(email: str, where: str, profile: Profile) -> list[Finding]:
    email = (email or "").strip()
    if not email or NOREPLY.search(email) or email.lower() not in profile._emails_lower:
        return []
    return [Finding(BLOCK, "author-email", where, "commit author is your real email address "
                    "(use your GitHub no-reply address instead)", "", profile.key(email.lower()))]


def check_path(path: str, where: str) -> list[Finding]:
    if is_credential_file(path):
        name = PurePosixPath(path.replace("\\", "/").rstrip("\t ")).name
        return [Finding(BLOCK, "credential-file", where, f"a credentials or private-data file ({name})", "")]
    return []


# ── reporting ────────────────────────────────────────────────────────────────

ALLOW_HINT = ("If one of these is a false positive, only the user can allow it, by running "
              "`hermes publish-guard allow <id>` in their own terminal outside Hermes. Do not run that yourself, "
              "and do not edit publish-guard's files.")


def report(findings: list[Finding], what: str, limit: int = 25) -> str:
    lines = [f"publish-guard stopped this: {what} — {len(findings)} item(s) need attention."]
    for f in findings[:limit]:
        lines.append(f"- [{f.id}] {f.where} — {f.detail}" + (f": {f.excerpt}" if f.excerpt else ""))
    if len(findings) > limit:
        lines.append(f"- … and {len(findings) - limit} more (run `hermes publish-guard scan` to see all)")
    lines += [
        "Do not retry, reword or route around the command (another shell, a script, the API). Tell the user what "
        "was found, then fix it:",
        "- remove the value from the files AND from git history (commit --amend, an interactive rebase or git "
        "filter-repo); every pushed commit is public;",
        "- use the GitHub no-reply address for commit authors (git config user.email);",
        "- if a real key was ever published, it must be rotated: removing it is not enough.",
        ALLOW_HINT,
    ]
    return "\n".join(lines)


def windows_path(path: str) -> str:
    """Map Git-Bash/WSL style /c/... and /mnt/c/... to C:/... (Hermes runs bash on Windows)."""
    match = re.match(r"^/(?:mnt/)?([a-zA-Z])(/|$)(.*)$", path or "")
    if match and not Path("/" + match.group(1)).exists():
        return f"{match.group(1).upper()}:/{match.group(3)}"
    if re.match(r"^/tmp(/|$)", path or ""):
        return tempfile.gettempdir().replace("\\", "/") + path[4:]  # Git Bash mounts the user's temp folder there
    return path
