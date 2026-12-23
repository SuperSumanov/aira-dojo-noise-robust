"""Local, small command vocabulary for the synthetic task. NOT a security sandbox."""
import os
from pathlib import Path
import re
import shutil
import subprocess
import time

from ledger import Rejected, check, regular

COMMANDS = (
    "git status --short",
    "git cat-file -p refs/workspace/parent",
    "git hash-object --no-filters -- solution.py",
    "wc -c solution.py config.json",
    "test -s notes.md",
)
FILE_LIMIT = 64 * 1024


class Deadline(TimeoutError):
    """For a model adapter that can confirm cancellation and drain."""


def edit(work, args):
    """Independent file implementation. Only bounded flat project files."""
    name = args["path"]
    if (not re.fullmatch(r"[A-Za-z0-9_][A-Za-z0-9_-]{0,62}\.(py|json|md|txt)", name)
            or re.fullmatch(r"(?i:con|prn|aux|nul|com[0-9]|lpt[0-9])", name.split(".")[0])):
        raise Rejected("use a plain project filename")
    path = work / name
    verb = args["command"]
    if verb == "create":
        if path.exists() or path.is_symlink():
            raise Rejected("file already exists")
        value = args["file_text"]
    else:
        if not path.is_file():
            raise Rejected("file not found")
        try:
            value = regular(path, FILE_LIMIT).decode()
        except UnicodeError as exc:
            raise Rejected("UTF-8 required") from exc
        if verb == "view":
            return value
        if verb == "insert":
            lines = value.splitlines(keepends=True)
            at = args["insert_line"]
            if type(at) is not int or not 0 <= at <= len(lines):
                raise Rejected("line offset out of range")
            value = "".join(lines[:at] + [args["new_str"] + "\n"] + lines[at:])
        elif verb == "str_replace":
            before = args["old_str"]
            if not before or value.count(before) != 1:
                raise Rejected("expected one unique nonempty match")
            value = value.replace(before, args["new_str"])
        else:
            raise Rejected("unknown edit")
    data = value.encode()
    if len(data) > FILE_LIMIT:
        raise Rejected("editor file too large")
    with path.open("xb" if verb == "create" else "wb") as dest:
        dest.write(data)
    return f"{name}: {len(data)} bytes"


def binaries():
    git = shutil.which("git")
    check(git, "install Git and add it to PATH")
    git = Path(git).resolve()
    bash = git.parent.parent / "bin" / "bash.exe" if os.name == "nt" else shutil.which("bash")
    check(bash and Path(bash).is_file(), "install Bash (Git for Windows on Windows)")
    return git, Path(bash).resolve()


class LocalBox:
    def __init__(self, root):
        self.root = root
        self.work = root / "work"
        self.git, self.bash = binaries()
        dirs = [str(self.git.parent), str(self.bash.parent)]
        if os.name == "nt":
            dirs.append(str(self.bash.parent.parent / "usr" / "bin"))
        self.env = {k: os.environ[k] for k in ("SystemRoot", "WINDIR") if k in os.environ}
        scratch = str(root / "scratch")
        self.env.update(PATH=os.pathsep.join(dirs), HOME=scratch, TMP=scratch, TEMP=scratch,
                        TMPDIR=scratch, LC_ALL="C", GIT_CONFIG_NOSYSTEM="1",
                        GIT_CONFIG_GLOBAL=os.devnull, GIT_OPTIONAL_LOCKS="0",
                        GIT_TERMINAL_PROMPT="0", GIT_CEILING_DIRECTORIES=str(root))

    def run(self, argv, left):
        check(left > 0, "tool deadline expired")
        # Timeout/launch failures propagate: never manufacture a drained tool receipt.
        return subprocess.run(argv, cwd=self.work, env=self.env, stdin=subprocess.DEVNULL,
                              stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                              timeout=min(left, 20), check=False)

    def bootstrap(self, left):
        end = time.monotonic() + left
        (self.root / "scratch").mkdir()
        # Blob + ref, no add, commit, hooks, user config or parent repository access.
        def git(*args):
            p = self.run([self.git, *args], end - time.monotonic())
            check(p.returncode == 0, "local Git initialization failed")
            return p.stdout.strip().decode("ascii")

        git("init", "--quiet", "--template=", "--initial-branch=demo", ".")
        check((self.work / ".git").is_dir(), "missing standalone Git directory")
        oid = git("hash-object", "-w", "--no-filters", "--", "solution.py")
        git("update-ref", "refs/workspace/parent", oid)

    def tool(self, name, args, left):
        if name == "text_editor":
            return dict(exit=0, text=edit(self.work, args))
        if name != "bash" or args["command"] not in COMMANDS:
            raise Rejected("not in the local command list")
        check((self.work / ".git").is_dir(), "missing local Git directory")
        cmd = COMMANDS[COMMANDS.index(args["command"])]
        p = self.run([self.bash, "--noprofile", "--norc", "-c", cmd], left)
        return dict(exit=p.returncode, text=p.stdout[:8192].decode("utf8", "replace"))
