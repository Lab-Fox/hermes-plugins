"""Split a shell command line into the commands it runs, the way bash reads it.

Pure text handling, no imports from Hermes. Publish Guard must see every command an agent's line runs, so this
knows the parts of the grammar that hide or fake one:

* comments and heredoc bodies are text, not commands (and an apostrophe in them opens no quote);
* redirections (``2>&1``, ``> log``, ``&>/dev/null``) belong to no argument list;
* ``$( )``, backticks and ``<( )`` run commands of their own, also inside double quotes;
* a quote that never closes is an ordinary character, so nothing after it disappears.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field

_MAX_DEPTH = 5  # real commands nest two or three deep; more only costs time
_SEPARATORS = ";|\n&"


@dataclass
class Segment:
    text: str = ""                       # the command, without redirections; $(...) is written as $()
    kind: str = "command"                # command | "(" | ")"  (a subshell: a cd inside it ends with it)
    stdin: str | None = None             # heredoc or here-string text
    stdin_expands: bool = False          # the heredoc's own $VAR and $( ) are filled in by the shell
    outputs: list[str] = field(default_factory=list)      # files it writes to through > or >>
    nested: list["Segment"] = field(default_factory=list)  # commands run by $( ), backticks and <( )
    piped: bool = False                  # its output goes to the next command


def split(command: str, _depth: int = 0) -> list[Segment]:
    return _Splitter(command or "", _depth).run()


class _Splitter:
    def __init__(self, text: str, depth: int):
        self.text, self.depth = text, depth
        self.out: list[Segment] = []
        self.current: list[str] = []
        self.seg = Segment()
        self.pending: list[tuple[Segment, str, bool, bool]] = []  # heredocs whose body starts after this line
        self.pos = 0

    def run(self, closing: str = "") -> list[Segment]:
        """Read until the end, or until the unquoted ``closing`` parenthesis of a $( )."""
        text, level = self.text, 0
        while self.pos < len(text):
            ch = text[self.pos]
            if ch == closing and level == 0:
                break
            if ch in "'\"":
                self._quoted(ch)
            elif ch == "\\":
                self._backslash()
            elif ch == "#" and self._at_word_start():
                end = text.find("\n", self.pos)
                self.pos = len(text) if end < 0 else end
            elif text.startswith("$(", self.pos) or (ch in "<>" and text.startswith("(", self.pos + 1)):
                self._substitution()
            elif ch == "`":
                self._backtick(quoted=False)
            elif ch in "<>" or text.startswith("&>", self.pos):
                self._redirect()
            elif ch in "()":
                self._flush()
                self.out.append(Segment(kind=ch))
                level += 1 if ch == "(" else -1
                self.pos += 1
            elif ch in _SEPARATORS:
                self._separator(ch)
            else:
                self.current.append(ch)
                self.pos += 1
        self._flush()
        return self.out

    # ── pieces ──────────────────────────────────────────────────────────────

    def _at_word_start(self) -> bool:
        return self.pos == 0 or self.text[self.pos - 1] in " \t\r\n;|&()"

    def _flush(self, piped: bool = False) -> None:
        self.seg.text = "".join(self.current).strip()
        self.seg.piped = piped
        if self.seg.text or self.seg.nested or self.seg.outputs or self.seg.stdin is not None \
                or any(item[0] is self.seg for item in self.pending):
            self.out.append(self.seg)
        self.current, self.seg = [], Segment()

    def _separator(self, ch: str) -> None:
        double = self.text.startswith(ch * 2, self.pos) and ch in "&|"
        self._flush(piped=ch == "|" and not double)
        self.pos += 2 if double else 1
        if ch == "\n" and self.pending:
            self._heredoc_bodies()

    def _backslash(self) -> None:
        following = self.text[self.pos + 1:self.pos + 2]
        if following == "\n":
            self.pos += 2  # line continuation
            return
        self.current.append("\\" + following)
        self.pos += 2

    def _closing_quote(self, quote: str, start: int) -> int:
        """Where the quote opened just before ``start`` ends, or -1. Knows \\" and $( ) inside double quotes."""
        i, text = start, self.text
        while i < len(text):
            if text[i] == quote:
                return i
            if quote == '"':
                if text[i] == "\\":
                    i += 2
                    continue
                if text.startswith("$(", i):
                    end = self._matching_paren(i + 2)
                    if end >= 0:
                        i = end + 1
                        continue
            i += 1
        return -1

    def _matching_paren(self, start: int) -> int:
        if self.depth >= _MAX_DEPTH:
            return self.text.find(")", start)
        inner = _Splitter(self.text, self.depth + 1)
        inner.pos = start
        inner.run(closing=")")
        return inner.pos if inner.pos < len(self.text) else -1

    def _quoted(self, quote: str) -> None:
        end = self._closing_quote(quote, self.pos + 1)
        if end < 0:  # never closed: a stray apostrophe, not the start of a string that swallows the rest
            self.current.append("\\" + quote)
            self.pos += 1
            return
        if quote == "'":
            self.current.append(self.text[self.pos:end + 1])
            self.pos = end + 1
            return
        self.current.append(quote)
        self.pos += 1
        while self.pos < end:
            if self.text[self.pos] == "\\":
                self.current.append(self.text[self.pos:self.pos + 2])
                self.pos += 2
            elif self.text.startswith("$(", self.pos):
                self._substitution()
            elif self.text[self.pos] == "`":
                self._backtick(quoted=True)
            else:
                self.current.append(self.text[self.pos])
                self.pos += 1
        self.current.append(quote)
        self.pos = end + 1

    def _substitution(self) -> None:
        start = self.pos + 2
        if self.depth >= _MAX_DEPTH:
            self.current.append(self.text[self.pos:start])
            self.pos = start
            return
        inner = _Splitter(self.text, self.depth + 1)
        inner.pos = start
        commands = inner.run(closing=")")
        self._add_nested(commands, self.text[start:inner.pos])
        self.pos = min(len(self.text), inner.pos + 1)

    def _backtick(self, quoted: bool) -> None:
        end = self.pos + 1
        while end < len(self.text) and self.text[end] != "`":
            end += 2 if self.text[end] == "\\" else 1
        if end >= len(self.text) or self.depth >= _MAX_DEPTH:
            self.pos += 1  # PowerShell's escape character, or a stray one
            return
        body = self.text[self.pos + 1:end].replace("\\`", "`")
        self._add_nested(split(body, self.depth + 1), body)
        self.pos = end + 1

    def _add_nested(self, commands: list[Segment], source: str) -> None:
        # "Here" written as a command: `cd "$(git rev-parse --show-toplevel)"` stays in this repository.
        here = re.fullmatch(r"\s*(pwd|git\s+rev-parse\s+--show-toplevel)\s*", source)
        self.current.append("." if here else "$()")
        self.seg.nested += commands

    def _redirect(self) -> None:
        text = self.text
        # `2>` and `{fd}>`: the number is part of the redirection when nothing separates them.
        while self.current and self.current[-1].isdigit() and len(self.current[-1]) == 1 and self._digits_are_a_word():
            self.current.pop()
        match = re.compile(r"&>>|&>|<<<|<<-|<<|<>|>>|>\||>&|<&|>|<").match(text, self.pos)
        operator = match.group(0)
        self.pos = match.end()
        while self.pos < len(text) and text[self.pos] in " \t":
            self.pos += 1
        target, quoted = self._word()
        if operator in ("<<", "<<-"):
            if target:
                self.pending.append((self.seg, target, operator == "<<-", quoted))
        elif operator == "<<<":
            self.seg.stdin, self.seg.stdin_expands = target, not quoted
        elif operator in (">", ">>", ">|", "&>", "&>>") and target not in ("/dev/null", "$null", "nul", "NUL"):
            self.seg.outputs.append(target)
        self.current.append(" ")

    def _digits_are_a_word(self) -> bool:
        joined = "".join(self.current)
        return bool(re.search(r"(^|\s)\d+$", joined))

    def _word(self) -> tuple[str, bool]:
        """The redirection's target, unquoted, and whether any of it was quoted."""
        text, out, quoted = self.text, [], False
        while self.pos < len(text):
            ch = text[self.pos]
            if ch in " \t\r\n;|&()<>":
                break
            if ch in "'\"":
                end = self._closing_quote(ch, self.pos + 1)
                if end < 0:
                    break
                out.append(text[self.pos + 1:end])
                quoted = True
                self.pos = end + 1
            elif ch == "\\":
                out.append(text[self.pos + 1:self.pos + 2])
                quoted = True
                self.pos += 2
            elif text.startswith("$(", self.pos):
                before = len(self.current)
                self._substitution()
                out += self.current[before:]
                del self.current[before:]
            else:
                out.append(ch)
                self.pos += 1
        return "".join(out), quoted

    def _heredoc_bodies(self) -> None:
        for segment, delimiter, strip_tabs, quoted in self.pending:
            lines = []
            while self.pos < len(self.text):
                end = self.text.find("\n", self.pos)
                line = self.text[self.pos:] if end < 0 else self.text[self.pos:end]
                self.pos = len(self.text) if end < 0 else end + 1
                line = line.rstrip("\r")
                if (line.lstrip("\t") if strip_tabs else line) == delimiter:
                    break
                lines.append(line)
            segment.stdin = "\n".join(lines)
            segment.stdin_expands = not quoted and bool(re.search(r"\$[\w({]|`", segment.stdin))
            if segment.stdin_expands and self.depth < _MAX_DEPTH:
                for found in re.finditer(r"\$\(|`", segment.stdin):
                    inner = _Splitter(segment.stdin, self.depth + 1)
                    inner.pos = found.end()
                    segment.nested += inner.run(closing=")" if found.group(0) == "$(" else "`")
        self.pending = []
