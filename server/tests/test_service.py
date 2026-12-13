"""Set Up Drop / Uninstall Drop (service.py, decision D-029): launchd is replaced by a fake, so these tests never
touch the real login agent."""

import json
import plistlib
import subprocess
import sys
from pathlib import Path

import pytest

from drop_server import cli, config, notify, service, tailscale


class FakeLaunchd:
    def __init__(self, process_path=sys.executable):
        self.calls = []
        self.loaded = False
        self.process_path = process_path

    def launchctl(self, *args):
        self.calls.append(args[0])
        if args[0] == "bootout":
            self.loaded = False
            return subprocess.CompletedProcess(args, 0, "", "")
        if args[0] == "bootstrap":
            self.loaded = True
            return subprocess.CompletedProcess(args, 0, "", "")
        if args[0] == "print":
            out = "\tpid = 4242\n" if self.loaded else ""
            return subprocess.CompletedProcess(args, 0 if self.loaded else 113, out, "")
        raise AssertionError(args)


@pytest.fixture
def mac(tmp_path, monkeypatch):
    """A fake home with Drop's folders, a bundled web dir and a fake launchd."""
    home = tmp_path / "home"
    home.mkdir()
    monkeypatch.setenv("HOME", str(home))
    for k in [k for k in list(__import__("os").environ) if k.startswith("DROP_")]:
        monkeypatch.delenv(k)
    data, logs, web = home / "data", home / "logs", tmp_path / "runtime" / "web"
    monkeypatch.setenv("DROP_DATA_DIR", str(data))
    monkeypatch.setenv("DROP_LOG_DIR", str(logs))
    monkeypatch.setenv("DROP_DEST_ROOT", str(home / "Received"))
    web.mkdir(parents=True)
    (web / "index.html").write_text("<!doctype html>")
    monkeypatch.setattr(service, "bundle_web_dir", lambda: web)
    fake = FakeLaunchd()
    monkeypatch.setattr(service, "_launchctl", fake.launchctl)
    monkeypatch.setattr(service, "_healthy", lambda port: fake.loaded)
    monkeypatch.setattr(service, "_process_path", lambda pid: fake.process_path)
    monkeypatch.setattr(tailscale, "find_cli", lambda: None)
    return {"home": home, "data": data, "logs": logs, "web": web, "launchd": fake}


def test_plist_runs_this_python_and_keeps_only_owner_settings():
    p = service.build_plist("/A/Drop.app/Contents/Resources/runtime/python/bin/python3", Path("/A/web"),
                            Path("/d"), Path("/l"),
                            {"DROP_DEST_ROOT": "/x", "DROP_WEB_DIR": "/old/web", "PATH": "/evil", "HOME": "/h"})
    assert p["ProgramArguments"][:4] == ["/A/Drop.app/Contents/Resources/runtime/python/bin/python3", "-I", "-B", "-m"]
    assert p["ProgramArguments"][4:] == ["drop_server", "serve", "--quiet"]
    assert p["EnvironmentVariables"] == {"PATH": service.PATH, "DROP_WEB_DIR": "/A/web", "DROP_DEST_ROOT": "/x"}
    assert p["KeepAlive"] is True and p["RunAtLoad"] is True and p["WorkingDirectory"] == "/d"


def test_setup_moves_drop_into_this_copy_and_removes_the_old_one(mac):
    data = mac["data"]
    old_py = data / "app" / "venv" / "bin" / "python"
    old_py.parent.mkdir(parents=True)
    old_py.write_text("")
    (data / "app" / "web").mkdir()
    agents = mac["home"] / "Library" / "LaunchAgents"
    agents.mkdir(parents=True)
    with open(agents / "com.drop.server.plist", "wb") as f:
        plistlib.dump({"Label": "com.drop.server", "ProgramArguments": [str(old_py), "-m", "drop_server", "serve"],
                       "EnvironmentVariables": {"PATH": "/usr/bin", "DROP_WEB_DIR": str(data / "app" / "web"),
                                                "DROP_MISSING_DRIVE": "hold"}}, f)
    mac["launchd"].loaded = True  # the old copy is running

    res = service.setup(serve=False, timeout=2)
    assert res["ok"], res
    plist = service.read_plist()
    assert plist["ProgramArguments"][0] == sys.executable
    env = plist["EnvironmentVariables"]
    assert env["DROP_WEB_DIR"] == str(mac["web"])           # this copy's phone app, not the old one
    assert env["DROP_MISSING_DRIVE"] == "hold"              # the owner's setting survives
    assert not (data / "app").exists()                      # the old server copy is gone
    assert (data / "config.toml").exists()
    assert mac["launchd"].calls.index("bootout") < mac["launchd"].calls.index("bootstrap")
    assert any("Removed the old server copy" in s for s in res["steps"])


def test_setup_reports_failure_when_this_copy_does_not_answer(mac):
    mac["launchd"].process_path = "/somewhere/else/python3"  # another server holds the port
    res = service.setup(serve=False, timeout=1)
    assert not res["ok"] and "did not start" in res["error"]


def test_setup_refuses_without_the_phone_app(mac, monkeypatch, tmp_path):
    monkeypatch.setattr(service, "bundle_web_dir", lambda: None)
    monkeypatch.setenv("DROP_WEB_DIR", str(tmp_path / "nothing"))
    res = service.setup(serve=False, timeout=1)
    assert not res["ok"] and "missing" in res["error"]
    assert service.read_plist() is None and mac["launchd"].calls == []


def test_uninstall_keeps_received_files_and_deletes_only_drops_own_folders(mac):
    received = mac["home"] / "Received"
    received.mkdir()
    (received / "photo.jpg").write_bytes(b"x")
    mac["data"].mkdir()
    (mac["data"] / "drop.db").write_bytes(b"")
    mac["logs"].mkdir()
    (mac["logs"] / "drop.log").write_text("")
    assert service.setup(serve=False, timeout=2)["ok"]

    res = service.uninstall(purge=False)
    assert res["ok"] and service.read_plist() is None and not mac["launchd"].loaded
    assert (mac["data"] / "drop.db").exists()  # kept for a later reinstall

    res = service.uninstall(purge=True)
    assert not mac["data"].exists() and not mac["logs"].exists()
    assert (received / "photo.jpg").read_bytes() == b"x"


def test_uninstall_purge_never_deletes_a_folder_that_is_not_drops(mac, monkeypatch):
    received = mac["home"] / "Received"
    received.mkdir()
    (received / "photo.jpg").write_bytes(b"x")
    monkeypatch.setenv("DROP_LOG_DIR", str(received))  # a mistaken setting must not cost the owner's files
    service.uninstall(purge=True)
    assert (received / "photo.jpg").exists()


def test_cli_setup_and_uninstall_print_json(monkeypatch, capsys):
    monkeypatch.setattr(service, "setup", lambda serve: {"ok": True, "steps": ["a"], "serve": "ok" if serve else None})
    monkeypatch.setattr(service, "uninstall", lambda purge: {"ok": False, "steps": [], "error": f"purge={purge}"})
    assert cli.main(["setup", "--json"]) == 0
    assert json.loads(capsys.readouterr().out) == {"ok": True, "steps": ["a"], "serve": "ok"}
    assert cli.main(["uninstall", "--json", "--purge"]) == 1
    assert json.loads(capsys.readouterr().out)["error"] == "purge=True"


def test_web_dir_default_inside_the_app(monkeypatch, tmp_path):
    monkeypatch.setattr(config, "REPO_ROOT", tmp_path / "no-repo")
    monkeypatch.setattr(sys, "prefix", str(tmp_path / "Drop.app" / "Contents" / "Resources" / "runtime" / "python"))
    assert config._default_web_dir() == tmp_path / "Drop.app" / "Contents" / "Resources" / "runtime" / "web"


def test_notifications_use_the_app_the_server_runs_from(monkeypatch, tmp_path):
    app = tmp_path / "Somewhere" / "Drop.app"
    exe = app / "Contents" / "MacOS" / "Drop"
    exe.parent.mkdir(parents=True)
    exe.write_text("#!/bin/sh\nexit 0\n")
    exe.chmod(0o755)
    monkeypatch.setattr(sys, "prefix", str(app / "Contents" / "Resources" / "runtime" / "python"))
    monkeypatch.setattr(notify, "APP_CANDIDATES", [])
    assert notify.app_binary() == str(exe)
