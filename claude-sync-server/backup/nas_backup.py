"""
nas_backup.py - Daily COMPLETE, unencrypted backup of the sync server's data to an SMB share.

Every run writes one folder per day into the share root, named YYYY-MM-DD,
holding a complete, plain copy of the server's data directory (sessions with
their .meta.json sidecars, users.json, memory). Any day can be restored by
copying its folder back, with any tool.

Files that did not change since the previous backup are HARD LINKS to the
previous day's copy, so a new day only costs the space of what changed.
Bundles never change after upload, so in practice only new pushes are sent.

Retention: the last 7 days, the newest backup of each of the last 4 weeks and
of each of the last 6 months; other day folders are deleted (hard links keep
the data that a kept day still uses).

The data directory is only read. Local state (the file list of each backup and
the status of the last run) lives in STATE_DIR, outside the share.

Settings (environment):
  CCS_NAS_HOST, CCS_NAS_SHARE, CCS_USER, CCS_PASSWORD   SMB connection
  BACKUP_SOURCE   data directory to back up         (default /data)
  STATE_DIR       local state + status              (default /state)
  BACKUP_TIME     daily start time HH:MM, local TZ   (default 03:00)
  KEEP_DAILY / KEEP_WEEKLY / KEEP_MONTHLY            (default 7 / 4 / 6)
  WARN_GB         status warning above this backup size (default 200)

Usage:
  python nas_backup.py run       one backup now (then retention)
  python nas_backup.py schedule  run every day at BACKUP_TIME (container mode)
  python nas_backup.py list      list the day folders on the share
  python nas_backup.py restore DAY TARGET
                                 copy a day folder back into an EMPTY local folder
                                 (or just copy the folder from the share with any tool)
"""

import datetime as dt
import hashlib
import json
import os
import sys
import time
import traceback
from pathlib import Path

DATE_FMT = "%Y-%m-%d"
CHUNK = 4 * 1024 * 1024
SKIP_PREFIXES = (".upload-",)          # partial uploads of the server


def env(name, default=None):
    v = os.environ.get(name, default)
    return v.strip() if isinstance(v, str) else v


# ─────────────────────────────────────────────
# Retention (pure, unit tested)
# ─────────────────────────────────────────────

def days_to_keep(days, today, keep_daily=7, keep_weekly=4, keep_monthly=6):
    """The day folders (dates) to keep: last N days, newest of the last N weeks / months."""
    days = sorted(set(days))
    keep = {d for d in days if (today - d).days < keep_daily and d <= today}
    weeks, months = {}, {}
    for d in days:
        if d > today:
            continue
        weeks[d.isocalendar()[:2]] = max(d, weeks.get(d.isocalendar()[:2], d))
        months[(d.year, d.month)] = max(d, months.get((d.year, d.month), d))
    keep.update(weeks[k] for k in sorted(weeks)[-keep_weekly:] if keep_weekly > 0)
    keep.update(months[k] for k in sorted(months)[-keep_monthly:] if keep_monthly > 0)
    return keep


# ─────────────────────────────────────────────
# Local side
# ─────────────────────────────────────────────

def scan_source(root: Path):
    """{relative posix path: (size, mtime_ns)} of every regular file (partial uploads skipped)."""
    out = {}
    for dirpath, dirnames, filenames in os.walk(root):
        dirnames.sort()
        for name in sorted(filenames):
            if name.startswith(SKIP_PREFIXES):
                continue
            p = Path(dirpath) / name
            try:
                st = p.stat()
            except FileNotFoundError:
                if p.is_symlink():
                    # an offloaded bundle whose Drive copy is not reachable (mount down):
                    # fail loudly instead of writing an incomplete "complete" backup
                    raise IOError(f"symlink target not reachable: {p} -> {os.readlink(p)}")
                continue
            if not p.is_file():
                continue
            out[p.relative_to(root).as_posix()] = (st.st_size, st.st_mtime_ns)
    return out


def sha256_of(path: Path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(CHUNK), b""):
            h.update(chunk)
    return h.hexdigest()


class State:
    """Local record of what each day folder contains: {rel: [size, mtime_ns, sha256]}."""

    def __init__(self, root: Path):
        self.root = root
        (root / "manifests").mkdir(parents=True, exist_ok=True)

    def manifest(self, day: str):
        try:
            return json.loads((self.root / "manifests" / f"{day}.json").read_text())
        except Exception:
            return None

    def save_manifest(self, day: str, data: dict):
        tmp = self.root / "manifests" / f".{day}.tmp"
        tmp.write_text(json.dumps(data, separators=(",", ":")))
        os.replace(tmp, self.root / "manifests" / f"{day}.json")

    def drop_manifest(self, day: str):
        (self.root / "manifests" / f"{day}.json").unlink(missing_ok=True)

    def save_status(self, status: dict):
        tmp = self.root / ".status.tmp"
        tmp.write_text(json.dumps(status, indent=2, ensure_ascii=False))
        os.replace(tmp, self.root / "status.json")


# ─────────────────────────────────────────────
# SMB side
# ─────────────────────────────────────────────

class Share:
    def __init__(self, host, share, user, password):
        import smbclient
        import smbclient.shutil
        self.smb = smbclient
        self.shutil = smbclient.shutil
        self.base = f"\\\\{host}\\{share}"
        smbclient.register_session(host, username=user, password=password)

    def path(self, *parts):
        return "\\".join([self.base] + [p.replace("/", "\\") for p in parts if p])

    def day_folders(self):
        out = []
        for e in self.smb.scandir(self.base):
            if e.is_dir():
                try:
                    out.append((dt.datetime.strptime(e.name, DATE_FMT).date(), e.name))
                except ValueError:
                    pass
        return sorted(out)

    def exists(self, *parts):
        try:
            self.smb.stat(self.path(*parts))
            return True
        except OSError:
            return False

    def makedirs(self, rel_dir):
        self.smb.makedirs(self.path(rel_dir), exist_ok=True)

    def upload(self, local: Path, rel: str):
        with open(local, "rb") as src, self.smb.open_file(self.path(rel), mode="wb") as dst:
            for chunk in iter(lambda: src.read(CHUNK), b""):
                dst.write(chunk)
        return self.smb.stat(self.path(rel)).st_size

    def link(self, src_rel: str, dst_rel: str):
        self.smb.link(self.path(src_rel), self.path(dst_rel))

    def size(self, rel):
        return self.smb.stat(self.path(rel)).st_size

    def rename(self, src_rel, dst_rel):
        self.smb.rename(self.path(src_rel), self.path(dst_rel))

    def rmtree(self, rel):
        self.shutil.rmtree(self.path(rel))

    def files_of(self, day):
        """Relative posix paths of all files in a day folder."""
        root = self.path(day)
        out = []
        for dirpath, dirnames, filenames in self.smb.walk(root):
            for name in filenames:
                out.append((dirpath + "\\" + name)[len(root) + 1:].replace("\\", "/"))
        return sorted(out)

    def download(self, rel, local: Path):
        local.parent.mkdir(parents=True, exist_ok=True)
        with self.smb.open_file(self.path(rel), mode="rb") as src, open(local, "wb") as dst:
            for chunk in iter(lambda: src.read(CHUNK), b""):
                dst.write(chunk)
        return local.stat().st_size

    def free_bytes(self):
        v = self.smb.stat_volume(self.base)
        return v.caller_available_size


# ─────────────────────────────────────────────
# One backup
# ─────────────────────────────────────────────

def run_backup(share: Share, source: Path, state: State, today: dt.date, log=print, limits=None):
    limits = limits or {}
    day = today.strftime(DATE_FMT)
    partial = f"{day}.partial"
    started = time.time()

    # previous complete day folder that has a local manifest -> hard link source
    folders = share.day_folders()
    prev_day, prev_manifest = None, None
    for d, name in reversed(folders):
        m = state.manifest(name)
        if m is not None:
            prev_day, prev_manifest = name, m
            break

    if share.exists(partial):             # leftover of an interrupted run
        share.rmtree(partial)
    share.makedirs(partial)

    files = scan_source(source)
    manifest, sent, linked, sent_bytes, total_bytes = {}, 0, 0, 0, 0
    made_dirs = set()
    for rel, (size, mtime_ns) in files.items():
        local = source / rel
        parent = rel.rsplit("/", 1)[0] if "/" in rel else ""
        if parent and parent not in made_dirs:
            share.makedirs(f"{partial}/{parent}")
            made_dirs.add(parent)
        old = prev_manifest.get(rel) if prev_manifest else None
        if old and old[0] == size and old[1] == mtime_ns:
            share.link(f"{prev_day}/{rel}", f"{partial}/{rel}")
            manifest[rel] = old
            linked += 1
        else:
            digest = sha256_of(local)
            if old and old[0] == size and old[2] == digest:
                share.link(f"{prev_day}/{rel}", f"{partial}/{rel}")
                linked += 1
            else:
                remote_size = share.upload(local, f"{partial}/{rel}")
                if remote_size != size:
                    raise IOError(f"size mismatch after upload: {rel} ({remote_size} != {size})")
                sent += 1
                sent_bytes += size
            manifest[rel] = [size, mtime_ns, digest]
        total_bytes += size

    # make the day folder appear complete in one step
    if share.exists(day):
        share.rename(day, f"{day}.old")
        share.rename(partial, day)
        share.rmtree(f"{day}.old")
    else:
        share.rename(partial, day)
    state.save_manifest(day, manifest)

    # retention
    names = {d: n for d, n in share.day_folders()}
    keep = days_to_keep(names.keys(), today, int(limits.get("daily", 7)),
                        int(limits.get("weekly", 4)), int(limits.get("monthly", 6)))
    removed = []
    for d, name in sorted(names.items()):
        if d not in keep:
            share.rmtree(name)
            state.drop_manifest(name)
            removed.append(name)

    # size of all kept days = unique data (hard links counted once, by local manifests)
    unique = {}
    for name in sorted(n for d, n in names.items() if d in keep):
        for rel, rec in (state.manifest(name) or {}).items():
            unique[(rel, rec[0], rec[2] if len(rec) > 2 else rec[1])] = rec[0]
    backup_bytes = sum(unique.values())

    status = {
        "ok": True, "day": day, "finished": dt.datetime.now().astimezone().isoformat(timespec="seconds"),
        "seconds": round(time.time() - started, 1), "files": len(files), "sent_files": sent,
        "linked_files": linked, "sent_bytes": sent_bytes, "day_bytes": total_bytes,
        "backup_bytes": backup_bytes, "kept_days": sorted(n for d, n in names.items() if d in keep),
        "removed_days": removed, "previous_day": prev_day, "share_free_bytes": share.free_bytes(),
    }
    warn_gb = float(limits.get("warn_gb", 200))
    if backup_bytes > warn_gb * 1024 ** 3:
        status["warning"] = f"backup size {backup_bytes / 1024 ** 3:.1f} GB is above {warn_gb:g} GB"
    state.save_status(status)
    log(f"[backup] {day}: {len(files)} files, {sent} sent ({sent_bytes / 1048576:.1f} MB), {linked} hard-linked, "
        f"backup total {backup_bytes / 1048576:.1f} MB, kept {status['kept_days']}, removed {removed}, "
        f"{status['seconds']} s" + (f" WARNING: {status['warning']}" if "warning" in status else ""))
    return status


def restore(share, day: str, target: Path, log=print):
    """Copy a complete day folder back into an empty local folder; verified by size."""
    target.mkdir(parents=True, exist_ok=True)
    if any(target.iterdir()):
        raise SystemExit(f"Target {target} is not empty - restore only into an empty folder")
    files = share.files_of(day)
    if not files:
        raise SystemExit(f"No backup folder {day} (or it is empty)")
    total = 0
    for rel in files:
        size = share.download(f"{day}/{rel}", target / rel)
        if size != share.size(f"{day}/{rel}"):
            raise IOError(f"size mismatch after download: {rel}")
        total += size
    log(f"[restore] {day} -> {target}: {len(files)} files, {total / 1048576:.1f} MB")
    return len(files), total


# ─────────────────────────────────────────────
# Entry points
# ─────────────────────────────────────────────

def _share():
    return Share(env("CCS_NAS_HOST"), env("CCS_NAS_SHARE"), env("CCS_USER"), env("CCS_PASSWORD"))


def _limits():
    return {"daily": env("KEEP_DAILY", "7"), "weekly": env("KEEP_WEEKLY", "4"),
            "monthly": env("KEEP_MONTHLY", "6"), "warn_gb": env("WARN_GB", "200")}


def run_once(log=print):
    state = State(Path(env("STATE_DIR", "/state")))
    try:
        return run_backup(_share(), Path(env("BACKUP_SOURCE", "/data")), state, dt.date.today(),
                          log=log, limits=_limits())
    except Exception as e:
        status = {"ok": False, "day": dt.date.today().strftime(DATE_FMT),
                  "finished": dt.datetime.now().astimezone().isoformat(timespec="seconds"), "error": f"{type(e).__name__}: {e}"}
        state.save_status(status)
        log(f"[backup] FAILED: {status['error']}")
        traceback.print_exc()
        return status


def seconds_until(hhmm: str, now: dt.datetime) -> float:
    h, m = (int(x) for x in hhmm.split(":"))
    nxt = now.replace(hour=h, minute=m, second=0, microsecond=0)
    if nxt <= now:
        nxt += dt.timedelta(days=1)
    return (nxt - now).total_seconds()


def schedule():
    at = env("BACKUP_TIME", "03:00")
    print(f"[backup] scheduled daily at {at} ({env('TZ', 'UTC')})", flush=True)
    while True:
        wait = seconds_until(at, dt.datetime.now())
        print(f"[backup] next run in {wait / 3600:.1f} h", flush=True)
        time.sleep(wait)
        run_once(log=lambda s: print(s, flush=True))


def main(argv):
    cmd = argv[1] if len(argv) > 1 else "run"
    if cmd == "run":
        return 0 if run_once().get("ok") else 1
    if cmd == "schedule":
        schedule()
    if cmd == "restore" and len(argv) == 4:
        restore(_share(), argv[2], Path(argv[3]))
        return 0
    if cmd == "list":
        for d, name in _share().day_folders():
            print(name)
        return 0
    print(__doc__)
    return 2


if __name__ == "__main__":
    sys.exit(main(sys.argv))
