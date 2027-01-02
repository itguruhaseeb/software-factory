"""Evidence for the harness report: screenshots of the running app and a guide to what was built.

Screenshots: the factory starts `app_command` in the workspace, waits until `app_url`
answers, and opens each page in `screenshot_pages` in a headless browser (Chrome,
Chromium or Edge, or the command in FACTORY_BROWSER). Then it stops the app.

The guide is built from the plan, the gate log and the screenshots. No model writes
it, so every line in it can be traced to a record the factory kept.

Everything goes under .factory/evidence/ in the workspace:
    screens/01-home.png ...   one picture per page
    screens.json              what was photographed, or why nothing was
    app.log                   what the app printed while it ran
    guide.json, GUIDE.md      the guide, as data and as Markdown
"""
from __future__ import annotations

import json
import os
import re
import shlex
import shutil
import signal
import subprocess
import tempfile
import time
import urllib.error
import urllib.request
from pathlib import Path

from . import features as F
from .config import Config

DIR = Path(".factory") / "evidence"
BROWSERS = ("chromium", "chromium-browser", "google-chrome", "google-chrome-stable", "chrome", "microsoft-edge", "msedge")
MAC_BROWSERS = ("/Applications/Google Chrome.app/Contents/MacOS/Google Chrome",
                "/Applications/Chromium.app/Contents/MacOS/Chromium",
                "/Applications/Microsoft Edge.app/Contents/MacOS/Microsoft Edge")
PNG = b"\x89PNG\r\n\x1a\n"
SHOT_NAME = re.compile(r"\d\d-[a-z0-9-]+\.png")


def evidence_dir(repo: Path) -> Path:
    return Path(repo) / DIR


def find_browser() -> list[str] | None:
    """The browser command, or None. FACTORY_BROWSER wins; "off" turns screenshots off."""
    env = os.environ.get("FACTORY_BROWSER", "").strip()
    if env:
        return None if env.lower() == "off" else shlex.split(env)
    for name in BROWSERS:
        path = shutil.which(name)
        if path:
            return [path]
    for path in MAC_BROWSERS:
        if Path(path).exists():
            return [path]
    return None


def shot_name(index: int, page: str) -> str:
    slug = re.sub(r"[^a-z0-9]+", "-", page.lower()).strip("-")[:40] or "home"
    return f"{index:02d}-{slug}.png"


def _local(url: str, timeout: float) -> int:
    """Fetch a local address without any proxy. Returns the HTTP status."""
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    try:
        with opener.open(url, timeout=timeout) as r:
            return r.status
    except urllib.error.HTTPError as err:
        return err.code


def _wait(url: str, timeout_s: int, proc: subprocess.Popen) -> str | None:
    """Wait until the app answers at url. Returns why it did not, or None."""
    end = time.monotonic() + timeout_s
    while time.monotonic() < end:
        if proc.poll() is not None:
            return f"The app stopped before it answered (exit code {proc.returncode}). See app.log."
        try:
            _local(url, 2)
            return None
        except (urllib.error.URLError, OSError):
            time.sleep(0.3)
    return f"The app did not answer at {url} within {timeout_s} seconds. See app.log."


def _stop(proc: subprocess.Popen) -> None:
    if proc.poll() is not None:
        return
    try:
        if hasattr(os, "killpg"):
            os.killpg(proc.pid, signal.SIGTERM)
        else:
            proc.terminate()
        proc.wait(timeout=5)
    except (ProcessLookupError, subprocess.TimeoutExpired):
        if hasattr(os, "killpg"):
            try:
                os.killpg(proc.pid, signal.SIGKILL)
            except ProcessLookupError:
                pass
        else:
            proc.kill()
        proc.wait(timeout=5)


def _stop_group(proc: subprocess.Popen) -> None:
    """Stop any helper processes the browser left behind in its group."""
    if hasattr(os, "killpg"):
        try:
            os.killpg(proc.pid, signal.SIGKILL)
        except (ProcessLookupError, PermissionError):
            pass


def _photograph(browser: list[str], url: str, target: Path) -> str | None:
    """One headless screenshot. Returns why it failed, or None.

    Chrome's sandbox needs kernel features that some hosts turn off (root, many containers,
    Ubuntu 24.04 runners). When the browser dies without a picture, it gets one more try
    without the sandbox. The page is the app the factory just built and started itself."""
    error = _one_shot(browser, url, target, sandbox=not (hasattr(os, "geteuid") and os.geteuid() == 0))
    if error and "--no-sandbox" not in browser:
        retry = _one_shot(browser, url, target, sandbox=False)
        return None if retry is None else f"{error} Without the sandbox: {retry}"
    return error


def _one_shot(browser: list[str], url: str, target: Path, sandbox: bool) -> str | None:
    with tempfile.TemporaryDirectory(prefix="factory-browser-") as profile:
        flags = ["--headless=new", "--disable-gpu", "--hide-scrollbars", "--no-first-run",
                 f"--user-data-dir={profile}", "--window-size=1280,800", f"--screenshot={target}"]
        if not sandbox:
            flags.insert(0, "--no-sandbox")
        # Output goes to a file, and the browser runs in its own process group: a browser's helper
        # processes can hold a pipe open after it dies, which would hang the harness forever.
        log = Path(profile) / "browser.log"
        try:
            with open(log, "w") as out:
                proc = subprocess.Popen([*browser, *flags, url], stdout=out, stderr=subprocess.STDOUT,
                                        stdin=subprocess.DEVNULL, start_new_session=True)
                try:
                    code = proc.wait(timeout=60)
                except subprocess.TimeoutExpired:
                    _stop(proc)
                    return "The browser took more than 60 seconds."
                finally:
                    _stop_group(proc)
        except OSError as err:
            return f"The browser could not start: {err}"
        text = log.read_text(errors="replace")
    if target.exists() and target.read_bytes()[:8] == PNG:
        return None
    lines = [ln for ln in text.splitlines() if ln.strip() and "stack trace" not in ln]
    return f"The browser made no picture (exit code {code}): {(lines[-1] if lines else 'no output')[:200]}"


def screenshots(repo: Path, cfg: Config) -> dict:
    """Start the app, photograph each page, stop the app. Writes screens.json and returns it."""
    out = evidence_dir(repo)
    shots = out / "screens"
    shutil.rmtree(shots, ignore_errors=True)
    shots.mkdir(parents=True, exist_ok=True)
    result: dict = {"app_command": cfg.app_command, "app_url": cfg.app_url, "pages": [], "skipped": ""}
    browser = find_browser()
    if not cfg.app_command:
        result["skipped"] = "No app_command in factory.toml, so there is no running app to photograph."
    elif not browser:
        result["skipped"] = "No Chrome, Chromium or Edge on this machine. Install one, or set FACTORY_BROWSER."
    else:
        base = cfg.app_url.rstrip("/")
        with open(out / "app.log", "w") as log:
            proc = subprocess.Popen(shlex.split(cfg.app_command), cwd=repo, stdout=log, stderr=subprocess.STDOUT,
                                    stdin=subprocess.DEVNULL, start_new_session=True)
            try:
                why = _wait(base + cfg.screenshot_pages[0], cfg.app_start_timeout_s, proc) if cfg.screenshot_pages else None
                for i, page in enumerate(cfg.screenshot_pages, 1):
                    name = shot_name(i, page)
                    error = why or _photograph(browser, base + page, shots / name)
                    result["pages"].append({"page": page, "url": base + page, "file": "" if error else name,
                                            "ok": not error, "error": error or ""})
            finally:
                _stop(proc)
    (out / "screens.json").write_text(json.dumps(result, indent=2))
    return result


def load_screens(repo: Path) -> dict | None:
    path = evidence_dir(repo) / "screens.json"
    return json.loads(path.read_text()) if path.exists() else None


def guide(repo: Path, cfg: Config, request: str = "") -> dict:
    """Write the guide to what was built. Returns it as data; GUIDE.md holds the same as Markdown."""
    from .web.harness import report

    h = report(repo, cfg)
    steps = {f.id: f.steps for f in F.load(repo)}
    screens = load_screens(repo) or {"pages": [], "skipped": "The screenshot step did not run."}
    passing = [f for f in h["features"] if f["passes"]]
    data = {
        "request": request.strip(),
        "summary": f"{len(passing)} of {len(h['features'])} features pass. Tested with {cfg.test_command}, "
                   f"{h['gate_runs']} gate runs.",
        "features": [{
            "id": f["id"], "description": f["description"], "passes": f["passes"], "state": f["state"],
            "confidence": f["confidence"], "level": f["level"],
            "how_to_check": steps.get(f["id"], []),
            "evidence": [s["name"] for s in f["signals"] if s["held"]],
            "open": "" if f["passes"] else (f.get("last_reason") or "Not passing yet.").splitlines()[0][:300],
        } for f in h["features"]],
        "screens": [p for p in screens["pages"] if p["ok"]],
        "screens_note": screens["skipped"] or "; ".join(
            f"{p['page']}: {p['error']}" for p in screens["pages"] if not p["ok"]),
    }
    out = evidence_dir(repo)
    out.mkdir(parents=True, exist_ok=True)
    (out / "guide.json").write_text(json.dumps(data, indent=2))
    (out / "GUIDE.md").write_text(markdown(data))
    return data


def markdown(data: dict) -> str:
    lines = ["# What was built", "",
             "The factory wrote this guide from the plan, the test runs and the screenshots. "
             "No model wrote it, so each line comes from a record of the run.", ""]
    if data["request"]:
        lines += ["## The request", "", *[f"> {line}" if line else ">" for line in data["request"].splitlines()], ""]
    lines += ["## Summary", "", data["summary"], "", "## Features", ""]
    for f in data["features"]:
        mark = "Passes" if f["passes"] else "Does not pass yet"
        lines += [f"### {f['id']}: {f['description']}", "",
                  f"{mark}. Confidence {f['confidence']} of 100 ({f['level']}).", "", "How to check it:", ""]
        lines += [f"- {s}" for s in f["how_to_check"]] or ["- No done rules were recorded."]
        if f["evidence"]:
            lines += ["", "What the factory checked: " + "; ".join(f["evidence"]) + "."]
        if f["open"]:
            lines += ["", f"What is still open: {f['open']}"]
        lines.append("")
    lines += ["## Screenshots", ""]
    for p in data["screens"]:
        lines += [f"![{p['page']}](screens/{p['file']})", f"`{p['page']}`", ""]
    if data["screens_note"]:
        lines += [f"Not photographed: {data['screens_note']}", ""]
    return "\n".join(lines)


def load_guide(repo: Path) -> dict | None:
    path = evidence_dir(repo) / "guide.json"
    return json.loads(path.read_text()) if path.exists() else None
