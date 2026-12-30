"""Phase 3 evidence: screenshots of the running app and the guide to what was built."""
import json
import os
from pathlib import Path
import socket
import sys

import pytest

from factory import evidence
from factory.config import Config, ConfigError


def built(line):
    """The demo project after the scripted agents have made every feature pass."""
    ln = line()
    for n in range(4):
        ln.run("Totals for each category, entries between two days, and the largest categories." if n == 0 else None)
    return ln


def port_free(port: int) -> bool:
    with socket.socket() as s:
        return s.connect_ex(("127.0.0.1", port)) != 0


def test_the_harness_photographs_the_running_app_and_stops_it(line):
    ln = built(line)
    shots = evidence.screenshots(ln.repo, ln.cfg())
    assert shots["skipped"] == ""
    assert [(p["page"], p["ok"], p["file"]) for p in shots["pages"]] == [("/", True, "01-home.png")]
    png = ln.repo / ".factory/evidence/screens/01-home.png"
    assert png.read_bytes()[:8] == evidence.PNG
    assert port_free(8765)    # the app was stopped afterwards
    assert json.loads((ln.repo / ".factory/evidence/screens.json").read_text()) == shots


def test_the_guide_comes_from_the_plan_and_the_run(line):
    ln = built(line)
    evidence.screenshots(ln.repo, ln.cfg())
    g = evidence.guide(ln.repo, ln.cfg(), "Expense totals\n\nTotals for each category.")
    assert g["summary"].startswith("3 of 3 features pass.")
    f1 = next(f for f in g["features"] if f["id"] == "F001")
    assert "An empty list gives an empty dict" in f1["how_to_check"]
    assert "Passed the gate and the inspector" in f1["evidence"] and f1["open"] == ""
    md = (ln.repo / ".factory/evidence/GUIDE.md").read_text()
    assert md.startswith("# What was built") and "> Expense totals" in md
    assert "![/](screens/01-home.png)" in md and "No model wrote it" in md


def test_no_app_command_means_no_screenshots_and_says_why(line):
    ln = line(app_command=None)
    shots = evidence.screenshots(ln.repo, ln.cfg())
    assert shots["pages"] == [] and "No app_command" in shots["skipped"]


def test_no_browser_means_no_screenshots_and_says_why(line, monkeypatch):
    monkeypatch.setenv("FACTORY_BROWSER", "off")
    ln = line()
    shots = evidence.screenshots(ln.repo, ln.cfg())
    assert shots["pages"] == [] and "No Chrome" in shots["skipped"]


def test_an_app_that_never_answers_is_stopped(line):
    ln = line(app_command=f"{sys.executable} -c 'import time; time.sleep(60)'", app_start_timeout_s=1)
    shots = evidence.screenshots(ln.repo, ln.cfg())
    assert not shots["pages"][0]["ok"] and "did not answer" in shots["pages"][0]["error"]


def test_an_app_that_crashes_is_reported(line):
    ln = line(app_command=f"{sys.executable} -c 'raise SystemExit(3)'")
    shots = evidence.screenshots(ln.repo, ln.cfg())
    assert "exit code 3" in shots["pages"][0]["error"]


@pytest.mark.parametrize("url", ["https://example.com", "http://10.0.0.5:8000", "http://example.com:8000"])
def test_screenshots_only_reach_this_machine(tmp_path, url):
    (tmp_path / "factory.toml").write_text(f'[factory]\napp_url = "{url}"\n')
    with pytest.raises(ConfigError, match="this machine"):
        Config.load(tmp_path)


def test_screenshot_pages_are_paths(tmp_path):
    (tmp_path / "factory.toml").write_text('[factory]\nscreenshot_pages = ["//evil.example/"]\n')
    with pytest.raises(ConfigError, match="starts with /"):
        Config.load(tmp_path)


def test_shot_names_are_safe():
    assert evidence.shot_name(1, "/") == "01-home.png"
    assert evidence.shot_name(2, "/reports/2026?x=../../y") == "02-reports-2026-x-y.png"
    assert evidence.SHOT_NAME.fullmatch(evidence.shot_name(3, "/a b/C"))


def test_factory_browser_off_and_custom(monkeypatch):
    monkeypatch.setenv("FACTORY_BROWSER", "off")
    assert evidence.find_browser() is None
    monkeypatch.setenv("FACTORY_BROWSER", "/opt/chrome --some-flag")
    assert evidence.find_browser() == ["/opt/chrome", "--some-flag"]


def test_a_browser_that_needs_the_sandbox_off_gets_a_second_try(line, monkeypatch, tmp_path):
    fake = tmp_path / "sandboxed_browser.py"
    real = __import__("pathlib").Path(__file__).parent / "fake_browser.py"
    fake.write_text("import sys, runpy\n"
                    "if '--no-sandbox' not in sys.argv:\n    sys.exit('sandbox unavailable')\n"
                    f"runpy.run_path({str(real)!r}, run_name='__main__')\n")
    monkeypatch.setenv("FACTORY_BROWSER", f"{sys.executable} {fake}")
    ln = built(line)
    shots = evidence.screenshots(ln.repo, ln.cfg())
    assert shots["pages"][0]["ok"], shots



def test_a_browser_that_hangs_is_stopped_and_its_helpers_too(line, monkeypatch, tmp_path):
    # the browser starts a helper that keeps its output open, then never makes a picture
    hang = tmp_path / "hanging_browser.py"
    pidfile = tmp_path / "helper.pid"
    hang.write_text("import subprocess, sys, time\n"
                    "p = subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(600)'])\n"
                    f"open({str(pidfile)!r}, 'w').write(str(p.pid))\n"
                    "time.sleep(600)\n")
    monkeypatch.setenv("FACTORY_BROWSER", f"{sys.executable} {hang}")
    real_wait = evidence.subprocess.Popen.wait

    def short_wait(self, timeout=None):   # 60 seconds in real use; 2 here
        return real_wait(self, timeout=2 if timeout == 60 else timeout)
    monkeypatch.setattr(evidence.subprocess.Popen, "wait", short_wait)
    ln = built(line)
    import time
    start = time.monotonic()
    shots = evidence.screenshots(ln.repo, ln.cfg())
    assert time.monotonic() - start < 30
    assert "more than 60 seconds" in shots["pages"][0]["error"]
    helper = int(pidfile.read_text())
    time.sleep(0.2)
    assert not alive(helper)


def alive(pid: int) -> bool:
    """True if the process runs. A zombie (dead, not yet reaped) counts as stopped."""
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    status = Path(f"/proc/{pid}/status")
    return not (status.exists() and "\nState:\tZ" in status.read_text())
