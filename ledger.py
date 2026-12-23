"""Host-only, atomic receipts. Never mounted in the agent or trainer."""
import contextlib
import hashlib
import json
import os
from pathlib import Path
import shutil
import stat
import time
import uuid


class Integrity(RuntimeError):
    pass


class Rejected(ValueError):
    """A correctable workspace/command issue, not an evaluator fault."""


def check(ok, msg):
    if not ok:
        raise Integrity(msg)


def encoded(x):
    return json.dumps(x, sort_keys=True, ensure_ascii=False, allow_nan=False,
                      separators=(",", ":")).encode()


def sha(content):
    return hashlib.sha256(content if isinstance(content, bytes) else encoded(content)).hexdigest()


def rd(p):
    return json.loads(Path(p).read_bytes())


def atomic(p, value):
    """No overwrite. Under exclusive per-run lock; incomplete temporary files aren't commits."""
    p = Path(p)
    p.parent.mkdir(parents=True, exist_ok=True)
    blob = value if isinstance(value, bytes) else encoded(value)
    if p.exists():
        check(p.read_bytes() == blob, "immutable receipt conflict")
        return
    tmp = p.with_name(".part-" + uuid.uuid4().hex)
    with tmp.open("xb") as f:
        f.write(blob)
        f.flush()
        os.fsync(f.fileno())
    if os.name == "nt":
        os.rename(tmp, p)  # refuses an existing destination on Windows
    else:
        os.link(tmp, p)
        tmp.unlink()
        fd = os.open(p.parent, os.O_DIRECTORY)
        try:
            os.fsync(fd)
        finally:
            os.close(fd)


@contextlib.contextmanager
def owner(root):
    with (root / "owner.lock").open("a+b") as f:
        if os.name == "nt":
            import msvcrt
            f.seek(0)
            msvcrt.locking(f.fileno(), msvcrt.LK_NBLCK, 1)
        else:
            import fcntl
            fcntl.flock(f, fcntl.LOCK_NB | fcntl.LOCK_EX)
        yield


class Log:
    def __init__(self, root):
        self.dir = Path(root) / "events"
        self.dir.mkdir(exist_ok=True)
        self.events = []
        self.tip = "0"*64
        for p in sorted(self.dir.glob("*.json")):
            v = rd(p)
            check(v["prev"] == self.tip and v["seq"] == len(self.events)
                  and p.stem == f"{v['seq']:06}", "event chain broken")
            self.events.append(v)
            self.tip = sha(v)

    def add(self, kind, **data):
        n = len(self.events)
        v = dict(kind=kind, seq=n, prev=self.tip, wall=time.time(),
                 mono=time.monotonic(), **data)
        atomic(self.dir / f"{n:06}.json", v)
        self.events.append(v)
        self.tip = sha(v)
        return v

    def all(self, kind):
        return [v for v in self.events if v["kind"] == kind]

    def last(self, kind):
        return next((v for v in reversed(self.events) if v["kind"] == kind), None)


def regular(p, cap):
    st = p.lstat()
    if not stat.S_ISREG(st.st_mode) or st.st_nlink != 1 or st.st_size > cap or p.is_symlink():
        raise Rejected("non-regular, linked or oversized artifact")
    return p.read_bytes()


def scan(work, include_git=False, *, revision=2):
    """Run only once writers have exited. Git commit is NOT a snapshot identity."""
    import ast
    files, semantics, total = {}, {}, 0
    if work.is_symlink():
        raise Rejected("linked workspace")
    for d, sub, names in os.walk(work, followlinks=False, onerror=lambda e: (_ for _ in ()).throw(e)):
        for name in list(sub):
            p = Path(d) / name
            if p.is_symlink() or getattr(p, "is_junction", lambda: False)():
                raise Rejected("linked directory")
            if name == ".git" and not include_git:
                sub.remove(name)
        for name in sorted(names):
            p = Path(d) / name
            key = p.relative_to(work).as_posix()
            if len(files) >= 4096 or len(key) > 320:
                raise Rejected("file limit")
            raw = regular(p, 16 << 20)
            total += len(raw)
            if total > 128 << 20:
                raise Rejected("workspace limit")
            files[key] = [sha(raw), p.stat().st_mode & 0o777]
            if key.endswith(".py"):
                try:
                    semantics[key] = sha(ast.dump(ast.parse(raw)))
                except (ValueError, SyntaxError, RecursionError):
                    semantics[key] = sha(raw)
            elif key.endswith(".json"):
                try:
                    semantics[key] = sha(json.loads(raw))
                except (UnicodeError, ValueError, RecursionError):
                    semantics[key] = sha(raw)
    # Store every file, but a README/new unused helper cannot by itself qualify as a second attempt.
    check(revision in (1,2), "unknown manifest version")
    settings = ("width", "threshold", "lr", "epochs")
    if revision == 1:  # read-only replay of the pre-12/14 synthetic record
        active = {"solution": semantics.get("solution.py")}
    else:
        from dependencies import relevant
        def source(key):
            blob = regular(work/key,16 << 20)
            check(sha(blob) == files[key][0], "module changed while scanning")
            return blob
        modules, settings = relevant(files,source,sha)
        active = {"modules": modules}
    if "config.json" in files:
        try:
            cfg = rd(work/"config.json")
            active["settings"] = {k: cfg[k] for k in settings if k in cfg}
            sha(active)
        except (ValueError, TypeError, UnicodeError, KeyError, RecursionError):
            active.pop("settings",None)
            active["invalid_config"] = files["config.json"][0]
    result = dict(files=files, implementation=sha(active), source_tree=sha(semantics), size=total)
    if revision==2:
        result.update(scan_revision=2, dependencies=sorted(modules), config_keys=settings)
    return result


def snapshot(root, work):
    manifest = scan(work)
    key = sha(manifest)
    target = root / "snapshots" / key
    if not (target / "manifest.json").exists():
        for filename, (digest, mode) in manifest["files"].items():
            data = regular(work / filename, 16 << 20)
            check(sha(data) == digest, "workspace changed during freeze")
            dest = target / "tree" / filename
            atomic(dest, data)
            if os.name != "nt":
                dest.chmod(mode)
        atomic(target / "manifest.json", manifest)
    check(rd(target / "manifest.json") == manifest and
          scan(target / "tree") == manifest and scan(work) == manifest, "snapshot drift")
    return key, manifest


def identity(path):
    return sha(regular(path, 64 << 20))


def budget_left(deadline):
    # Both clocks; same boot only. Time while the orchestrator was absent is spent.
    return min(deadline["mono"] - time.monotonic(), deadline["wall"] - time.time())


def after(seconds):
    return {"mono": time.monotonic() + seconds, "wall": time.time() + seconds}
