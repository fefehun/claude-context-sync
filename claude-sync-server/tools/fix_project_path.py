"""
fix_project_path.py - Server-side repair of a session's original folder (project_path).

Problem: clients take the session's folder from the FIRST `cwd` recorded in the
session. A session that was started somewhere else (e.g. in a temporary scratch
folder) and moved later into its real project folder then shows the wrong
folder: wrong "Project:" name, wrong `project_path`, wrong pull target.

The bundle itself knows the real folder: its session metadata ends with
`projectPath` = the session's Claude project folder (".../projects/<encoded>"),
where <encoded> is the working folder with every non-alphanumeric character
replaced by "-" (e.g. D:\\workspaces\\code-servers-ws -> D--workspaces-code-servers-ws).
This tool reads each bundle completely (streamed, small memory), takes every
`cwd` of the session and picks the one whose encoded form is that folder name
(the last such one). Normalized cwds like "${PROJECTS}/code-servers-ws" match by
their relative part. No match -> nothing is changed for that bundle.

It then (only with --apply):
  * writes project_path into the bundle's .meta.json sidecar (atomic write);
  * with --move-folder, moves all versions of the session (bundle + sidecar)
    into the project folder named after that folder (as the server names them).
Bundles themselves are never modified. Encrypted bundles are skipped.

Usage (normally through fix-project-path.sh, inside a container):
  python fix_project_path.py DATA_DIR (--session PREFIX | --all) [--set-var NAME=VALUE ...] [--apply] [--move-folder]
Output: one line per bundle, then a summary. Exit code 0 = ok, 1 = error.
"""

import argparse
import codecs
import gzip
import json
import os
import re
import sys
import uuid
from pathlib import Path

CHUNK = 1024 * 1024
KEEP = 64 * 1024        # longer than any cwd / projectPath value
META_SUFFIX = ".meta.json"
_CWD_RE = re.compile(r'"cwd"\s*:\s*("(?:[^"\\]|\\.)*")')
_PP_RE = re.compile(r'"projectPath"\s*:\s*("(?:[^"\\]|\\.)*")')
_SAFE = re.compile(r"[^A-Za-z0-9._-]+")


def encode_dir(path: str) -> str:
    """Claude Code's project folder name for a working folder."""
    return re.sub(r"[^a-zA-Z0-9]", "-", path)


def project_dir_name(project_path: str) -> str:
    """'<anything>/projects/<encoded>' -> '<encoded>' ('' if it is not such a path)."""
    p = project_path.replace("\\", "/").rstrip("/")
    head, _, last = p.rpartition("/")
    return last if head.endswith("/projects") or head == "projects" else ""


def matches(cwd: str, dir_name: str) -> bool:
    if not cwd or not dir_name:
        return False
    if encode_dir(cwd) == dir_name:
        return True
    m = re.match(r"^\$\{[A-Z_]+\}[\\/](.+)$", cwd)     # normalized: ${PROJECTS}/rel
    return bool(m) and dir_name.endswith("-" + encode_dir(m.group(1)))


def expand(path: str, variables: dict) -> str:
    """
    Replace ${NAME} with the value given for it (--set-var NAME=VALUE), so a
    normalized cwd like ${PROJECTS}/code-servers-ws becomes the real path of the
    pushing machine. A Windows value (drive letter or backslash) gives a Windows path.
    """
    out, windows = path, False
    for name, value in (variables or {}).items():
        token = "${" + name + "}"
        if token in out:
            v = value.rstrip("\\/")
            out = out.replace(token, v)
            windows = windows or bool(re.match(r"^[A-Za-z]:", v)) or "\\" in v
    return out.replace("/", "\\") if windows else out


def folder_name(cwd: str) -> str:
    """The server's project folder name for a working folder (its last part)."""
    last = cwd.replace("\\", "/").rstrip("/").split("/")[-1]
    return _SAFE.sub("-", last).strip("-.")[:200]


def scan_bundle(path: Path):
    """(ordered distinct cwds, last projectPath) of a bundle, read as a stream."""
    opener = gzip.open if path.name.endswith(".gz") else open
    cwds, seen, pp = [], set(), ""
    dec = codecs.getincrementaldecoder("utf-8")("replace")
    buf = ""
    with opener(path, "rb") as f:
        while True:
            chunk = f.read(CHUNK)
            final = not chunk
            buf += dec.decode(chunk, final)
            # matches that START before `limit` are complete (no value is KEEP long);
            # the rest of the buffer is kept for the next round
            limit = len(buf) if final else max(0, len(buf) - KEEP)
            for m in _CWD_RE.finditer(buf, 0, len(buf)):
                if m.start() >= limit:
                    break
                v = json.loads(m.group(1))
                if isinstance(v, str) and v and v not in seen:
                    seen.add(v)
                    cwds.append(v)
            for m in _PP_RE.finditer(buf):
                if m.start() >= limit:
                    break
                v = json.loads(m.group(1))
                if isinstance(v, str) and project_dir_name(v):
                    pp = v
            if final:
                break
            buf = buf[limit:]
    return cwds, pp


def choose(cwds, project_path):
    """The real working folder: the last cwd matching the Claude project folder, else None."""
    name = project_dir_name(project_path)
    hits = [c for c in cwds if matches(c, name)]
    return hits[-1] if hits else None


def read_meta(bundle: Path) -> dict:
    try:
        d = json.loads((bundle.parent / (bundle.name + META_SUFFIX)).read_text(encoding="utf-8"))
        return d if isinstance(d, dict) else {}
    except Exception:
        return {}


def write_meta(bundle: Path, meta: dict) -> None:
    target = bundle.parent / (bundle.name + META_SUFFIX)
    tmp = bundle.parent / f".upload-{uuid.uuid4().hex}"
    tmp.write_text(json.dumps(meta, ensure_ascii=False, indent=2), encoding="utf-8")
    os.replace(tmp, target)


def is_bundle(p: Path) -> bool:
    return p.is_file() and not p.name.endswith(META_SUFFIX) and not p.name.startswith(".") \
        and ".bundle" in p.name


def find_bundles(data: Path, prefix):
    root = data / "sessions"
    for user in sorted(root.iterdir()) if root.is_dir() else []:
        if not user.is_dir():
            continue
        for proj in sorted(user.iterdir()):
            if not proj.is_dir():
                continue
            for f in sorted(proj.iterdir()):
                if is_bundle(f) and (prefix is None or f.name.startswith(prefix)):
                    yield user.name, proj, f


def run(data: Path, prefix, apply=False, move_folder=False, out=print, variables=None) -> dict:
    stats = {"bundles": 0, "fixed": 0, "unchanged": 0, "no_match": 0, "encrypted": 0, "moved": 0}
    moves = {}      # (user, session_id) -> new folder name
    for user, proj, f in list(find_bundles(data, prefix)):
        stats["bundles"] += 1
        if f.name.endswith(".enc"):
            stats["encrypted"] += 1
            out(f"SKIP encrypted  {user}/{proj.name}/{f.name}")
            continue
        cwds, pp = scan_bundle(f)
        real = choose(cwds, pp)
        meta = read_meta(f)
        # the path the client sent already belongs to the project folder: keep it
        # (it is the real, not normalized, path of the pushing machine)
        if meta.get("project_path") and matches(meta["project_path"], project_dir_name(pp)):
            real = meta["project_path"]
        elif real is not None:
            real = expand(real, variables)
        if real is None:
            stats["no_match"] += 1
            out(f"NO MATCH        {user}/{proj.name}/{f.name}  (project dir {project_dir_name(pp) or '?'}, "
                f"{len(cwds)} cwd(s)) - left unchanged")
            continue
        new_folder = folder_name(real)
        if move_folder and new_folder and new_folder != proj.name:
            moves[(user, f.name.split("_", 1)[0])] = new_folder
        if meta.get("project_path") == real:
            stats["unchanged"] += 1
            out(f"OK              {user}/{proj.name}/{f.name}  project_path = {real}")
            continue
        stats["fixed"] += 1
        out(f"{'FIXED' if apply else 'WOULD FIX'}       {user}/{proj.name}/{f.name}  "
            f"project_path: {meta.get('project_path') or '(none)'!s} -> {real}")
        if apply:
            meta = dict(meta) or {"session_id": f.name.split("_", 1)[0]}
            meta["project_path"] = real
            meta["project_path_fixed"] = "1"
            write_meta(f, meta)

    for (user, sid), new_folder in sorted(moves.items()):
        dest = data / "sessions" / user / new_folder
        for u, proj, f in list(find_bundles(data, sid)):
            if u != user or proj == dest or not f.name.startswith(sid):
                continue
            out(f"{'MOVED' if apply else 'WOULD MOVE'}      {user}/{proj.name}/{f.name} -> {user}/{new_folder}/")
            stats["moved"] += 1
            if apply:
                dest.mkdir(parents=True, exist_ok=True)
                side = f.parent / (f.name + META_SUFFIX)
                os.replace(f, dest / f.name)
                if side.exists():
                    os.replace(side, dest / side.name)
                try:
                    proj.rmdir()           # only if now empty
                except OSError:
                    pass
    out("SUMMARY " + json.dumps({**stats, "applied": apply}))
    return stats


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("data_dir")
    g = ap.add_mutually_exclusive_group(required=True)
    g.add_argument("--session", help="session id or its prefix (at least 8 characters)")
    g.add_argument("--all", action="store_true")
    ap.add_argument("--apply", action="store_true", help="write the changes (default: dry run)")
    ap.add_argument("--set-var", action="append", default=[], metavar="NAME=VALUE",
                    help="value of a path variable on the pushing machine, e.g. PROJECTS=D:\\workspaces "
                         "(turns ${PROJECTS}/x into D:\\workspaces\\x); repeatable")
    ap.add_argument("--move-folder", action="store_true",
                    help="also move the session's versions into the project folder named after the real folder")
    a = ap.parse_args(argv)
    if a.session is not None and len(a.session) < 8:
        ap.error("--session needs at least 8 characters")
    variables = {}
    for item in a.set_var:
        name, sep, value = item.partition("=")
        if not sep or not re.match(r"^[A-Z_]+$", name) or not value:
            ap.error(f"--set-var needs NAME=VALUE (NAME in capitals), got {item!r}")
        variables[name] = value
    try:
        run(Path(a.data_dir), None if a.all else a.session, apply=a.apply, move_folder=a.move_folder,
            variables=variables)
        return 0
    except Exception as e:
        print(f"ERROR {type(e).__name__}: {e}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
