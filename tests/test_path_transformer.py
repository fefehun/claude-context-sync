"""PathTransformer.denormalize must produce native paths (0.8.3 fix: no backslashes on Linux/macOS)."""
import os
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from src import path_transformer as pt  # noqa: E402


def make(tmp_path, home, projects):
    t = pt.PathTransformer(config_path=str(tmp_path / "pm.json"))
    t.mappings = {"devices": {"d": {"HOME": home, "PROJECTS": projects, "CLAUDE_DIR": home + "/.claude"}},
                  "currentDevice": "d"}
    t.current_device = "d"
    return t


def test_posix_paths_stay_posix(tmp_path, monkeypatch):
    monkeypatch.setattr(pt.os, "sep", "/")
    t = make(tmp_path, "/home/me", "/home/me/projects")
    assert t.denormalize("/home/u/giant") == "/home/u/giant"                    # untemplated
    assert t.denormalize("${PROJECTS}/app/src") == "/home/me/projects/app/src"
    assert t.denormalize(t.normalize("/home/me/projects/app")) == "/home/me/projects/app"   # round trip


def test_windows_keeps_backslashes(tmp_path, monkeypatch):
    monkeypatch.setattr(pt.os, "sep", "\\")
    t = make(tmp_path, "C:\\Users\\me", "C:\\Users\\me\\projects")
    assert t.denormalize("${PROJECTS}/app/src") == "C:\\Users\\me\\projects\\app\\src"
