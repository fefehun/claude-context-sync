"""Unit tests of the NAS backup (no network: an in-memory share with hard-link semantics)."""
import datetime as dt
import os
import time

import nas_backup as nb

D = dt.date


def test_retention_daily_weekly_monthly():
    today = D(2026, 6, 30)
    days = [today - dt.timedelta(days=i) for i in range(400)]
    keep = nb.days_to_keep(days, today)
    assert all((today - dt.timedelta(days=i)) in keep for i in range(7))
    assert len([d for d in keep if (today - d).days >= 7]) <= 4 + 6
    assert D(2026, 1, 31) in keep and D(2025, 12, 31) not in keep      # 6 months: Jan..Jun
    assert D(2026, 6, 21) in keep                                        # a Sunday of the last 4 weeks
    assert nb.days_to_keep([], today) == set()


class FakeShare:
    """Paths -> shared bytearray objects; link() shares the object like a hard link."""

    def __init__(self):
        self.files, self.dirs, self.uploads = {}, set(), 0

    def day_folders(self):
        out = []
        for d in self.dirs:
            if "/" not in d:
                try:
                    out.append((dt.datetime.strptime(d, nb.DATE_FMT).date(), d))
                except ValueError:
                    pass
        return sorted(out)

    def exists(self, rel):
        return rel in self.dirs or rel in self.files

    def makedirs(self, rel):
        parts = rel.split("/")
        for i in range(1, len(parts) + 1):
            self.dirs.add("/".join(parts[:i]))

    def upload(self, local, rel):
        self.files[rel] = [bytearray(open(local, "rb").read())]
        self.uploads += 1
        return len(self.files[rel][0])

    def link(self, src, dst):
        self.files[dst] = self.files[src]

    def rename(self, src, dst):
        for coll in (self.files, ):
            for k in [k for k in coll if k == src or k.startswith(src + "/")]:
                coll[dst + k[len(src):]] = coll.pop(k)
        self.dirs = {dst + d[len(src):] if (d == src or d.startswith(src + "/")) else d for d in self.dirs}

    def rmtree(self, rel):
        self.files = {k: v for k, v in self.files.items() if not (k == rel or k.startswith(rel + "/"))}
        self.dirs = {d for d in self.dirs if not (d == rel or d.startswith(rel + "/"))}

    def free_bytes(self):
        return 10 ** 12

    def files_of(self, day):
        return sorted(k[len(day) + 1:] for k in self.files if k.startswith(day + "/"))

    def download(self, rel, local):
        local.parent.mkdir(parents=True, exist_ok=True)
        local.write_bytes(bytes(self.files[rel][0]))
        return local.stat().st_size

    def size(self, rel):
        return len(self.files[rel][0])


def write(p, data):
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_bytes(data)


def test_complete_days_hard_links_and_retention(tmp_path):
    src, st = tmp_path / "data", nb.State(tmp_path / "state")
    write(src / "sessions/u/p/a.bundle.gz", b"A" * 1000)
    write(src / "sessions/u/p/a.bundle.gz.meta.json", b'{"x":1}')
    write(src / "users.json", b"{}")
    write(src / "sessions/u/p/.upload-123", b"partial")          # never backed up
    share = FakeShare()

    s1 = nb.run_backup(share, src, st, D(2026, 12, 3), log=lambda *_: None)
    assert s1["ok"] and s1["sent_files"] == 3 and s1["linked_files"] == 0
    assert "2026-12-03/sessions/u/p/a.bundle.gz" in share.files
    assert not any(".upload-" in k for k in share.files)

    # next day: a new bundle + a changed sidecar; the old bundle is a hard link
    write(src / "sessions/u/p/b.bundle.gz", b"B" * 500)
    time.sleep(0.01)
    write(src / "sessions/u/p/a.bundle.gz.meta.json", b'{"x":2}')
    s2 = nb.run_backup(share, src, st, D(2026, 12, 4), log=lambda *_: None)
    assert s2["sent_files"] == 2 and s2["linked_files"] == 2
    a3, a4 = share.files["2026-12-03/sessions/u/p/a.bundle.gz"], share.files["2026-12-04/sessions/u/p/a.bundle.gz"]
    assert a3 is a4                                                  # one copy on the share
    assert bytes(share.files["2026-12-03/sessions/u/p/a.bundle.gz.meta.json"][0]) == b'{"x":1}'
    assert bytes(share.files["2026-12-04/sessions/u/p/a.bundle.gz.meta.json"][0]) == b'{"x":2}'
    # every day folder is complete
    for day in ("2026-12-03", "2026-12-04"):
        assert f"{day}/users.json" in share.files

    # same day again: replaced in place, still complete; touch without change -> linked by hash
    os.utime(src / "users.json", None)
    s3 = nb.run_backup(share, src, st, D(2026, 12, 4), log=lambda *_: None)
    assert s3["sent_files"] == 0 and s3["linked_files"] == 4
    assert not any(k.startswith("2026-12-04.") for k in share.dirs)

    # 20 days later: the old dailies outside the window are removed, data a kept day uses survives
    s4 = nb.run_backup(share, src, st, D(2026, 12, 24), log=lambda *_: None)
    assert s4["removed_days"] == ["2026-12-03"]                     # not in the last 7 days, not newest of its week/month
    assert s4["kept_days"] == ["2026-12-04", "2026-12-24"]
    assert not any(k.startswith("2026-12-03") for k in share.files)
    assert share.files["2026-12-24/sessions/u/p/a.bundle.gz"][0] == bytearray(b"A" * 1000)


def test_seconds_until():
    now = dt.datetime(2026, 12, 3, 20, 0)
    assert nb.seconds_until("03:00", now) == 7 * 3600
    assert nb.seconds_until("21:30", now) == 1.5 * 3600


def test_restore_into_empty_folder_only(tmp_path):
    import pytest
    src, st = tmp_path / "data", nb.State(tmp_path / "state")
    write(src / "sessions/u/p/a.bundle.gz", b"A" * 100)
    write(src / "users.json", b'{"u":1}')
    share = FakeShare()
    nb.run_backup(share, src, st, D(2026, 12, 3), log=lambda *_: None)
    out = tmp_path / "restored"
    assert nb.restore(share, "2026-12-03", out, log=lambda *_: None) == (2, 107)
    assert (out / "users.json").read_bytes() == b'{"u":1}'
    assert (out / "sessions/u/p/a.bundle.gz").read_bytes() == b"A" * 100
    with pytest.raises(SystemExit):
        nb.restore(share, "2026-12-03", out, log=lambda *_: None)        # not empty
    with pytest.raises(SystemExit):
        nb.restore(share, "2026-01-01", tmp_path / "x", log=lambda *_: None)  # no such day


def test_offloaded_bundles_are_backed_up_and_a_broken_link_fails_the_run(tmp_path):
    import pytest
    src, st = tmp_path / "data", nb.State(tmp_path / "state")
    drive = tmp_path / "gdrive" / "sessions/u/p"
    drive.mkdir(parents=True)
    (drive / "old.bundle.gz").write_bytes(b"OLD" * 100)
    write(src / "users.json", b"{}")
    (src / "sessions/u/p").mkdir(parents=True)
    (src / "sessions/u/p/old.bundle.gz").symlink_to(drive / "old.bundle.gz")    # offloaded to Drive
    share = FakeShare()
    s = nb.run_backup(share, src, st, D(2026, 12, 3), log=lambda *_: None)
    assert s["sent_files"] == 2
    assert bytes(share.files["2026-12-03/sessions/u/p/old.bundle.gz"][0]) == b"OLD" * 100   # the content, not a link
    (drive / "old.bundle.gz").unlink()                                          # Drive mount down
    with pytest.raises(IOError):
        nb.run_backup(share, src, st, D(2026, 12, 4), log=lambda *_: None)
    assert "2026-12-04" not in share.dirs
