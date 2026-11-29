"""The one tool the model gets: a shell that runs only the Flagsmith CLI and the skill's stop rule.

It is not a real shell. It parses the small subset of POSIX sh the skill's own commands use and
refuses everything else before anything runs:

* commands: ``flagsmith ...`` and ``python scripts/stop_rule.py ...`` (``python3`` and ``py`` too);
* pipes between them, brace groups ``{ a; b; }`` (the skill's look), ``;``, ``&&`` and newlines;
* ``NAME=value`` and ``NAME=$(allowed command)`` assignments, kept for the session, and ``$NAME`` /
  ``${NAME}`` expansion (the skill's ``$E``, ``$X`` and ``$A``); an unset variable is refused, as with ``set -u``;
* ``'...'`` and ``"..."`` quoting, ``# comments``, here-documents (``--input - <<'EOF'``) and ``2>&1``.

Anything else (another program, ``>`` or ``<`` redirection, backticks, ``||``, ``&``, subshells) is
refused with a message saying what is allowed. Inside ``flagsmith`` it also refuses the commands and
flags that would print a credential, log in, rebind the checkout or point the CLI somewhere else.

The harness supplies ``runner(argv, stdin) -> (returncode, stdout, stderr)``, which holds the
Flagsmith URL and key in the child's environment; the model never sees them. Every output is passed
through ``scrub`` with the harness's secrets before the model or the transcript gets it.
"""

from __future__ import annotations

import posixpath
import re
from dataclasses import dataclass, field
from typing import Callable

Runner = Callable[[list[str], str | None], tuple[int, str, str]]

ALLOWED_HELP = ("only `flagsmith ...`, `python scripts/stop_rule.py ...` and "
                "`sh scripts/<setup|start|look|complete|rollback|cleanup>.sh "
                "...` may run here, with pipes, "
                "{ a; b; } groups, ;, &&, NAME=value or NAME=$(...) assignments and here-documents")
FLAGSMITH = ("flagsmith", "flagsmith.exe")
PYTHON = ("python", "python3", "py")
STOP_RULE = "scripts/stop_rule.py"
SHELLS = ("sh", "bash")
SCRIPTS = ("setup.sh", "start.sh", "look.sh", "complete.sh", "rollback.sh", "cleanup.sh")
# Never from the model: a DELETE (or any method that edits in place), a delete/remove subcommand, or any change to
# variation weights or allocations. A stand-in owner's blind "yes" once deleted an experiment; these refuse it here.
WRITE_METHODS_OK = ("GET", "POST")
BANNED_POSITIONAL = {"delete", "remove", "rm", "destroy"}
BANNED_WEIGHT_FLAGS = ("--weight", "--weights", "--percentage", "--allocation")
BANNED_IN_BODY = re.compile(r"percentage_allocation|multivariate_feature_state_values|rollout_percentage|"
                            r"multivariate_options|default_percentage_allocation", re.I)
# flagsmith subcommands (first words) the model may not run: they print or store credentials, or rebind the checkout
BANNED_WORDS = {("init",), ("login",), ("logout",), ("auth", "login"), ("auth", "logout"), ("auth", "token"),
                ("environment", "key"), ("env", "key")}
BANNED_FLAGS = ("--api-url", "--sdk-api-url", "--config-path", "-c")
BANNED_IN_ARGS = re.compile(r"api-keys|master-api-keys|/users?/|/auth/", re.I)
# Archiving (or unarchiving) a flag only goes through scripts/cleanup.sh, with the person's typed "archive <flag>".
BANNED_ARCHIVE_FLAGS = ("--archive", "--unarchive")
BANNED_ARCHIVE_BODY = re.compile(r"is_archived", re.I)
MAX_OUTPUT = 6000


class Refused(Exception):
    """The command is outside the allowlist; nothing was run."""


# ------------------------------------------------------------------------------------------------- parsing


@dataclass
class Word:
    parts: list  # ("lit", str) | ("var", name) | ("sub", Script)
    quoted_any: bool = False

    def literal(self) -> str | None:
        if all(k == "lit" for k, _ in self.parts):
            return "".join(v for _, v in self.parts)
        return None


@dataclass
class Cmd:
    words: list[Word]
    heredoc: tuple[str, bool] | None = None  # (body, expand)


@dataclass
class Group:
    script: "Script"


@dataclass
class Assign:
    name: str
    value: Word


@dataclass
class Pipeline:
    elements: list  # Cmd | Group


@dataclass
class Script:
    items: list = field(default_factory=list)  # (Assign | Pipeline, connector) ; connector is ";" or "&&"


_NAME = re.compile(r"[A-Za-z_][A-Za-z0-9_]*")
_ASSIGN = re.compile(r"([A-Za-z_][A-Za-z0-9_]*)=")


class _Parser:
    def __init__(self, text: str):
        self.s = text
        self.i = 0
        self.pending_heredocs: list[tuple[Cmd, str, bool]] = []

    # -- low level

    def peek(self, n: int = 1) -> str:
        return self.s[self.i:self.i + n]

    def at_end(self) -> bool:
        return self.i >= len(self.s)

    def skip_blanks(self) -> None:
        while not self.at_end():
            c = self.s[self.i]
            if c in " \t":
                self.i += 1
            elif c == "\\" and self.peek(2) in ("\\\n", "\\\r"):
                self.i += 2
                if self.peek() == "\n":
                    self.i += 1
            elif c == "#":
                while not self.at_end() and self.s[self.i] != "\n":
                    self.i += 1
            else:
                return

    def newline(self) -> None:
        """Consume one newline, then the bodies of any here-documents opened on that line."""
        if self.peek() == "\r":
            self.i += 1
        self.i += 1
        for cmd, delim, expand in self.pending_heredocs:
            lines = []
            while True:
                if self.at_end():
                    raise Refused(f"here-document not closed: no line `{delim}`")
                j = self.s.find("\n", self.i)
                line = self.s[self.i:] if j < 0 else self.s[self.i:j]
                self.i = len(self.s) if j < 0 else j + 1
                if line.rstrip("\r").strip() == delim:
                    break
                lines.append(line.rstrip("\r"))
            cmd.heredoc = ("\n".join(lines) + "\n", expand)
        self.pending_heredocs = []

    # -- grammar

    def script(self, closer: str | None = None) -> Script:
        sc = Script()
        while True:
            self.skip_blanks()
            if self.at_end():
                if closer:
                    raise Refused(f"missing `{closer}`")
                break
            c = self.peek()
            if c in "\r\n":
                self.newline()
                continue
            if c == ";":
                self.i += 1
                continue
            if closer and c == closer and closer == "}":
                self.i += 1
                return sc
            if closer == ")" and c == ")":
                self.i += 1
                return sc
            item = self.statement()
            self.skip_blanks()
            conn = ";"
            if self.peek(2) == "&&":
                self.i += 2
                conn = "&&"
            elif self.peek(2) == "||":
                raise Refused("`||` is not allowed; " + ALLOWED_HELP)
            sc.items.append((item, conn))
        return sc

    def statement(self):
        m = _ASSIGN.match(self.s, self.i)
        if m:
            self.i = m.end()
            value = self.word(allow_empty=True)
            self.skip_blanks()
            if not self.at_end() and self.peek() not in ";\r\n}&)":
                raise Refused("`NAME=value command` (an environment prefix) is not allowed; assign on its own")
            return Assign(m.group(1), value)
        elements = [self.element()]
        while True:
            self.skip_blanks()
            if self.peek() == "|" and self.peek(2) != "||":
                self.i += 1
                self.skip_blanks()
                while self.peek() in ("\n", "\r"):
                    self.newline()
                    self.skip_blanks()
                elements.append(self.element())
            else:
                break
        return Pipeline(elements)

    def element(self):
        self.skip_blanks()
        c = self.peek()
        if c == "{" and self.peek(2)[1:2] in (" ", "\t", "\n", "\r"):
            self.i += 1
            return Group(self.script(closer="}"))
        if c == "(":
            raise Refused("subshells `( ... )` are not allowed; use { a; b; }")
        words: list[Word] = []
        cmd = Cmd(words)
        while True:
            self.skip_blanks()
            if self.at_end():
                break
            c = self.peek()
            if c in ";\r\n|)" or self.peek(2) == "&&":
                break
            if c == "}" and words:
                break
            if c == "&":
                raise Refused("background `&` is not allowed; " + ALLOWED_HELP)
            if self.peek(4) == "2>&1":
                self.i += 4
                continue
            if self.peek(2) == "<<":
                self.i += 2
                if self.peek() == "-":
                    self.i += 1
                self.skip_blanks()
                dw = self.word()
                delim = "".join(v for k, v in dw.parts if k == "lit")
                if not delim:
                    raise Refused("here-document needs a delimiter")
                self.pending_heredocs.append((cmd, delim, not dw.quoted_any))
                continue
            if c in "<>":
                raise Refused("redirection with < or > is not allowed; " + ALLOWED_HELP)
            if c == "`":
                raise Refused("backticks are not allowed; use NAME=$(flagsmith ...)")
            words.append(self.word())
        if not words:
            raise Refused("empty command")
        return cmd

    def word(self, allow_empty: bool = False) -> Word:
        parts: list = []
        quoted = False
        buf: list[str] = []

        def flush():
            if buf:
                parts.append(("lit", "".join(buf)))
                buf.clear()

        while not self.at_end():
            c = self.peek()
            if c in " \t\r\n;|&<>)":
                break
            if c == "`":
                raise Refused("backticks are not allowed; use NAME=$(flagsmith ...)")
            if c == "'":
                quoted = True
                j = self.s.find("'", self.i + 1)
                if j < 0:
                    raise Refused("unclosed single quote")
                buf.append(self.s[self.i + 1:j])
                self.i = j + 1
            elif c == '"':
                quoted = True
                self.i += 1
                while True:
                    if self.at_end():
                        raise Refused("unclosed double quote")
                    d = self.peek()
                    if d == '"':
                        self.i += 1
                        break
                    if d == "\\" and self.peek(2)[1:2] in ('"', "\\", "$", "`"):
                        buf.append(self.s[self.i + 1])
                        self.i += 2
                    elif d == "$":
                        flush()
                        parts.append(self.dollar())
                    elif d == "`":
                        raise Refused("backticks are not allowed; use NAME=$(flagsmith ...)")
                    else:
                        buf.append(d)
                        self.i += 1
            elif c == "\\":
                nxt = self.peek(2)[1:2]
                if nxt in ("\n", "\r"):
                    break
                buf.append(nxt)
                self.i += 2
            elif c == "$":
                flush()
                parts.append(self.dollar())
            else:
                buf.append(c)
                self.i += 1
        flush()
        if not parts and not allow_empty and not quoted:
            raise Refused(f"unexpected character {self.peek()!r}")
        return Word(parts or [("lit", "")], quoted)

    def dollar(self):
        self.i += 1
        if self.peek() == "(":
            if self.peek(2) == "((":
                raise Refused("arithmetic $(( )) is not allowed")
            self.i += 1
            return ("sub", self.script(closer=")"))
        if self.peek() == "{":
            j = self.s.find("}", self.i)
            name = self.s[self.i + 1:j] if j > 0 else ""
            if not _NAME.fullmatch(name):
                raise Refused("only plain ${NAME} expansion is allowed")
            self.i = j + 1
            return ("var", name)
        m = _NAME.match(self.s, self.i)
        if not m:
            return ("lit", "$")
        self.i = m.end()
        return ("var", m.group(0))


def parse(text: str) -> Script:
    p = _Parser(text)
    sc = p.script()
    if p.pending_heredocs:
        raise Refused("here-document body missing")
    return sc


# ------------------------------------------------------------------------------------------------- checking


def _script_name(path: str) -> str | None:
    parts = posixpath.normpath(path.replace("\\", "/")).split("/")
    return parts[-1] if parts[-2:-1] == ["scripts"] and parts[-1] in SCRIPTS else None


def _command_kind(words: list[str]) -> str:
    head = words[0]
    if head in SHELLS:
        if len(words) < 2 or _script_name(words[1]) is None:
            raise Refused("sh may only run scripts/setup.sh, start.sh, look.sh, complete.sh, rollback.sh or "
                          "cleanup.sh; " + ALLOWED_HELP)
        return "script"
    if _script_name(head):
        return "script"
    if posixpath.basename(head.replace("\\", "/")) in FLAGSMITH:
        return "flagsmith"
    if head in PYTHON:
        if len(words) < 2 or posixpath.normpath(words[1].replace("\\", "/")).split("/")[-2:] != ["scripts",
                                                                                                    "stop_rule.py"]:
            raise Refused(f"python may only run {STOP_RULE}; " + ALLOWED_HELP)
        return "stop_rule"
    raise Refused(f"`{head}` is not allowed; " + ALLOWED_HELP)


def check_flagsmith_args(args: list[str], body: str | None = None) -> None:
    positional = [a for a in args if not a.startswith("-")]
    for i, a in enumerate(args):
        method = None
        if a in ("-X", "--method", "--request") and i + 1 < len(args):
            method = args[i + 1]
        elif a.startswith("--method=") or a.startswith("--request="):
            method = a.split("=", 1)[1]
        elif a.startswith("-X") and len(a) > 2:
            method = a[2:].lstrip("=")
        if method is not None and method.upper() not in WRITE_METHODS_OK:
            raise Refused(f"`-X {method}` is not allowed: no DELETE, PUT or PATCH from the agent, whoever said yes. "
                          "Experiments are the record of a decision and stay; cleanup is a later code change")
    if BANNED_POSITIONAL & {p.lower() for p in positional}:
        raise Refused("delete and remove commands are not allowed here, whoever said yes")
    for a in args:
        if a.split("=")[0] in BANNED_WEIGHT_FLAGS:
            raise Refused("changing variation weights or allocations is not allowed here: it changes who sees what "
                          "and invalidates or reverses the experiment. Set-up goes through scripts/setup.sh")
    if any(BANNED_IN_BODY.search(x) for x in [*args, body or ""]):
        raise Refused("a body or field that sets allocations, weights or the rollout is not allowed here; create the "
                      "experiment with scripts/setup.sh and end it with scripts/complete.sh")
    if any(a.split("=")[0] in BANNED_ARCHIVE_FLAGS for a in args) or any(
            BANNED_ARCHIVE_BODY.search(x) for x in [*args, body or ""]):
        raise Refused("archiving a flag is not allowed here directly: once the code change has shipped, ask the person "
                      "to type \"archive <flag>\" and run sh scripts/cleanup.sh <experiment id> --archive --confirm "
                      "\"<what they typed>\"")
    for banned in BANNED_WORDS:
        if tuple(positional[:len(banned)]) == banned:
            raise Refused(f"`flagsmith {' '.join(banned)}` is not allowed here: the harness holds the credentials "
                          "and the checkout is already bound to the project and environment")
    for a in args:
        if a.split("=")[0] in BANNED_FLAGS:
            raise Refused(f"`{a.split('=')[0]}` is not allowed: the harness points the CLI at the lab")
        if BANNED_IN_ARGS.search(a):
            raise Refused("API key, user and auth endpoints are not allowed here")


def _check_static(sc: Script) -> None:
    for item, _ in sc.items:
        if isinstance(item, Assign):
            _check_word(item.value)
            continue
        for el in item.elements:
            if isinstance(el, Group):
                _check_static(el.script)
                continue
            head = el.words[0].literal()
            if head is None:
                raise Refused("the command name must be written out, not taken from a variable")
            second = el.words[1].literal() if len(el.words) > 1 else None
            kind = _command_kind([head] + ([second] if second is not None else []))
            lits = [w.literal() for w in el.words]
            if kind == "flagsmith" and None not in lits:
                check_flagsmith_args(lits[1:], el.heredoc[0] if el.heredoc else None)
            if kind == "script" and el.heredoc is not None:
                raise Refused("the scripts take arguments, not a here-document")
            for w in el.words:
                _check_word(w)


def _check_word(w: Word) -> None:
    for k, v in w.parts:
        if k == "sub":
            _check_static(v)


def check(text: str) -> Script:
    """Parse and check the whole command before anything runs. Raises Refused."""
    sc = parse(text)
    if not sc.items:
        raise Refused("empty command")
    _check_static(sc)
    return sc


# ------------------------------------------------------------------------------------------------- running


def scrub(text: str, secrets: list[str]) -> str:
    for s in secrets:
        if s and len(s) >= 6:
            text = text.replace(s, "<redacted>")
    text = re.sub(r"\bser\.[A-Za-z0-9]{8,}", "<redacted>", text)
    return re.sub(r"\bsk-[A-Za-z0-9_\-]{16,}", "<redacted>", text)


@dataclass
class Result:
    output: str
    returncode: int
    argvs: list[list[str]]  # every command that ran, as the model wrote it (after expansion)
    refused: str | None = None
    runs: list = field(default_factory=list)  # (argv, returncode, stdout) for each command that ran


class Shell:
    """Session state (variables) plus the allowlist, around a runner the harness provides."""

    def __init__(self, runner: Runner, secrets: list[str] | None = None, max_output: int = MAX_OUTPUT):
        self.runner = runner
        self.secrets = list(secrets or [])
        self.vars: dict[str, str] = {}
        self.max_output = max_output
        self.person_said = ""  # the person's latest message; a --confirm-env value must appear in it

    def run(self, text: str) -> Result:
        try:
            sc = check(text)
        except Refused as exc:
            msg = f"REFUSED by the harness, nothing ran: {exc}"
            return Result(msg, 126, [], refused=str(exc))
        self._argvs: list[list[str]] = []
        self._runs: list = []
        self._err: list[str] = []
        try:
            out, rc = self._script(sc, None)
        except Refused as exc:
            msg = f"REFUSED by the harness: {exc}"
            return Result(scrub(msg, self.secrets), 126, self._argvs, refused=str(exc), runs=self._runs)
        text_out = out
        if self._err:
            text_out = (out.rstrip("\n") + "\n" if out.strip() else "") + "".join(self._err)
        text_out = scrub(text_out, self.secrets)
        if rc != 0:
            text_out = (text_out.rstrip("\n") + "\n" if text_out.strip() else "") + f"[exit status {rc}]"
        if len(text_out) > self.max_output:
            text_out = text_out[:self.max_output] + f"\n[output cut at {self.max_output} characters; use --jq]"
        return Result(text_out if text_out.strip() else "(no output)", rc, self._argvs, runs=self._runs)

    def _check_confirm(self, argv: list[str]) -> None:
        """``--confirm-env NAME`` stands for the person typing the environment's name: it must be in their words.

        ``--confirm PHRASE`` (rollback.sh's "rollback <id>", cleanup.sh's "archive <flag>") likewise, ignoring case.
        cleanup.sh ``--archive`` needs one; rollback.sh without one only shows the diff.
        """
        script = next((_script_name(a) for a in argv[:2] if _script_name(a)), None)
        if script == "cleanup.sh" and "--archive" in argv and not any(
                a == "--confirm" or a.startswith("--confirm=") for a in argv):
            raise Refused("cleanup.sh --archive needs --confirm \"archive <flag>\" typed by the person. Ask them to type it")
        for i, a in enumerate(argv):
            val = argv[i + 1] if a == "--confirm" and i + 1 < len(argv) else (
                a.split("=", 1)[1] if a.startswith("--confirm=") else None)
            if val is not None and (not val.strip() or val.strip().lower() not in self.person_said.lower()):
                raise Refused(f"--confirm {val!r} is not in the person's last message: only the person can confirm "
                              "this. Ask them to type it")
        for i, a in enumerate(argv):
            val = argv[i + 1] if a == "--confirm-env" and i + 1 < len(argv) else (
                a.split("=", 1)[1] if a.startswith("--confirm-env=") else None)
            if val is not None and (not val.strip() or val not in self.person_said):
                raise Refused(f"--confirm-env {val!r} is not in the person's last message: only the person can type "
                              "the environment's name. Ask them to type it")

    # -- execution

    def _expand(self, w: Word) -> str:
        out = []
        for k, v in w.parts:
            if k == "lit":
                out.append(v)
            elif k == "var":
                out.append(self._var(v))
            else:
                text, _ = self._script(v, None)
                out.append(text.rstrip("\n"))
        return "".join(out)

    def _expand_heredoc(self, body: str) -> str:
        return re.sub(r"\$\{([A-Za-z_][A-Za-z0-9_]*)\}|\$([A-Za-z_][A-Za-z0-9_]*)",
                      lambda m: self._var(m.group(1) or m.group(2)), body)

    def _var(self, name: str) -> str:
        """Like `set -u`: an unset variable is an error, not an empty string in an API path."""
        if name not in self.vars:
            raise Refused(f"${name} is not set in this session; set it first (for example "
                          f"E=$(flagsmith config --jq .environment.value)); variables persist between calls")
        return self.vars[name]

    def _script(self, sc: Script, stdin: str | None) -> tuple[str, int]:
        outs, rc = [], 0
        for item, conn in sc.items:
            if isinstance(item, Assign):
                self.vars[item.name] = self._expand(item.value)
                rc = 0
            else:
                o, rc = self._pipeline(item, stdin)
                outs.append(o)
            if conn == "&&" and rc != 0:
                break
        return "".join(outs), rc

    def _pipeline(self, pl: Pipeline, stdin: str | None) -> tuple[str, int]:
        data, rc = stdin, 0
        for el in pl.elements:
            if isinstance(el, Group):
                data, rc = self._script(el.script, data)
            else:
                data, rc = self._cmd(el, data)
        return data or "", rc

    def _cmd(self, cmd: Cmd, stdin: str | None) -> tuple[str, int]:
        argv = [self._expand(w) for w in cmd.words]
        kind = _command_kind(argv)
        if kind == "flagsmith":
            check_flagsmith_args(argv[1:], cmd.heredoc[0] if cmd.heredoc else None)
        if kind == "script":
            self._check_confirm(argv)
        if cmd.heredoc is not None:
            body, expand = cmd.heredoc
            stdin = self._expand_heredoc(body) if expand else body
        self._argvs.append(argv)
        rc, out, err = self.runner(argv, stdin)
        self._runs.append((argv, rc, scrub(out, self.secrets)))
        if err:
            self._err.append(err if err.endswith("\n") else err + "\n")
        return out, rc


__all__ = ["Shell", "Result", "Refused", "check", "parse", "scrub", "check_flagsmith_args"]
