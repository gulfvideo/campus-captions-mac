"""NDI output: the wall, as an NDI source a switcher can key over video.

Off by default and nothing here runs until it is switched on: no process, no
library load, no log line. Switched on, the relay starts native/ndi_helper -
a small Swift program that renders the real /wall page off-screen and sends
each frame through the NDI library - and stops it again when switched off.
A separate process because a web view needs a macOS run loop the relay does
not have, and because "off" should cost exactly nothing.

The NDI library is NDI's own and is not shipped with Campus Captions. It is
looked for where NDI's installer puts it; when it is missing, switching NDI
on reports NOT_INSTALLED with the download link and starts nothing.

Settings on the page are a draft. Nothing reaches a running feed until
"Update output" posts them, and then the helper takes them over its stdin
without dropping the NDI source - see apply().

NDI(R) is a registered trademark of Vizrt NDI AB. https://ndi.video
"""

from __future__ import annotations

import asyncio
import json
import os
import secrets
import subprocess
import sys
import urllib.parse
from pathlib import Path

from .tunnel import child_env

FROZEN = getattr(sys, "frozen", False)
NATIVE_DIR = Path(sys._MEIPASS, "relay", "native") if FROZEN else \
    Path(__file__).resolve().parent / "native"
BINARY = NATIVE_DIR / "build" / "ndi_helper"
SOURCES = (NATIVE_DIR / "ndi_helper.swift", NATIVE_DIR / "ndi.h")

# NDI's own redistributable installer (the SDK headers' NDILIB_REDIST_URL).
DOWNLOAD_URL = "http://ndi.link/NDIRedistV6Apple"
NOT_INSTALLED = ("The NDI runtime is not installed on this Mac. Install it from "
                 f"{DOWNLOAD_URL}, then turn NDI output on again.")
# Where that installer puts the library, then where the NDI SDK does.
LIBRARY_PATHS = (
    "/usr/local/lib/libndi.dylib",
    "/Library/NDI SDK for Apple/lib/macOS/libndi.dylib",
)

SOURCE_NAME = "Campus Captions"
KEYS = ("alpha", "green")
# Exact rates as the fractions NDI wants; 29.97 is 30000/1001, not 2997/100.
RATES = {"29.97": (30000, 1001), "30": (30, 1), "59.94": (60000, 1001), "60": (60, 1)}
MIN_SIDE, MAX_SIDE = 64, 7680
DEFAULTS = {"enabled": False, "key": "alpha", "width": 1920, "height": 1080,
            "fps": "29.97", "url": ""}
# Wall parameters that must not come from a pasted URL: the output key is the
# helper's own, `relay` points the page at another server, `debug` paints a
# diagnostics box into the feed.
DROPPED_PARAMS = ("key", "relay", "debug")


def find_library() -> str | None:
    """Looked up every time: installing NDI while the app runs just works."""
    env_dir = os.environ.get("NDI_RUNTIME_DIR_V6", "")
    paths = ([str(Path(env_dir) / "libndi.dylib")] if env_dir else []) + list(LIBRARY_PATHS)
    return next((p for p in paths if Path(p).is_file()), None)


def clean(raw: dict) -> dict:
    """`raw` over the defaults, validated. Raises ValueError with a message
    fit to show the operator."""
    out = {**DEFAULTS, **{k: v for k, v in raw.items() if k in DEFAULTS}}
    if type(out["enabled"]) is not bool:
        raise ValueError("enabled must be true or false")
    if out["key"] not in KEYS:
        raise ValueError("key must be alpha or green")
    out["fps"] = str(out["fps"])
    if out["fps"] not in RATES:
        raise ValueError(f"frame rate must be one of {', '.join(RATES)}")
    for side in ("width", "height"):
        if type(out[side]) is not int or not MIN_SIDE <= out[side] <= MAX_SIDE:
            raise ValueError(f"{side} must be a whole number from {MIN_SIDE} to {MAX_SIDE}")
    if not isinstance(out["url"], str) or len(out["url"]) > 2000:
        raise ValueError("the wall URL is too long")
    out["url"] = out["url"].strip()
    return out


def wall_url(port: int, pasted: str, key: str) -> str:
    """The page the helper loads. Only the query string of what was pasted
    survives: the host is always this relay on loopback, whatever the pasted
    URL said, so a pasted link can never point the feed at another site."""
    query = urllib.parse.urlsplit(pasted).query if "?" in pasted else pasted
    pairs = [(k, v) for k, v in urllib.parse.parse_qsl(query, keep_blank_values=True)
             if k not in DROPPED_PARAMS]
    return (f"http://127.0.0.1:{port}/wall?"
            + urllib.parse.urlencode(pairs + [("key", key)]))


def _ensure_built() -> str | None:
    """Compile the helper if missing or stale. Returns an error, or None.
    Same arrangement as capture/backends/apple_speech.py."""
    if FROZEN:
        return None if BINARY.exists() else "ndi_helper is missing from this app bundle"
    if BINARY.exists() and BINARY.stat().st_mtime >= max(s.stat().st_mtime for s in SOURCES):
        return None
    try:
        result = subprocess.run([str(NATIVE_DIR / "build.sh")], capture_output=True,
                                text=True, timeout=180, env=child_env(
                                    {k: os.environ[k] for k in ("DEVELOPER_DIR", "SDKROOT")
                                     if k in os.environ}))
    except FileNotFoundError:
        return "Xcode command line tools not found (swiftc/codesign unavailable)"
    except subprocess.TimeoutExpired:
        return "building ndi_helper timed out"
    if result.returncode != 0:
        return f"failed to build ndi_helper: {result.stderr.strip()[-500:]}"
    return None


class NdiOutput:
    """One per relay session. `settings["enabled"]` is the operator's intent;
    `running` is whether the helper is alive right now."""

    def __init__(self, settings: dict, port: int):
        try:
            self.settings = clean(settings)
        except ValueError as exc:      # a hand-edited event.toml
            print(f"[ndi] ignoring [ndi] in the config file: {exc}")
            self.settings = dict(DEFAULTS)
        self.port = port
        # The helper's own wall key, so NDI keeps working when the operator
        # turns on wall output keys. Never leaves this process and its child.
        self.wall_key = secrets.token_urlsafe(12)
        self.running = False
        self.receivers = False
        self.error: str | None = None
        self._proc: asyncio.subprocess.Process | None = None
        self._task: asyncio.Task | None = None

    def _config(self) -> str:
        s = self.settings
        n, d = RATES[s["fps"]]
        return json.dumps({"url": wall_url(self.port, s["url"], self.wall_key),
                           "width": s["width"], "height": s["height"],
                           "fps_n": n, "fps_d": d, "key": s["key"]})

    async def apply(self, settings: dict) -> None:
        """Make the feed match `settings` (already clean()ed). A running
        helper is told over stdin, so the NDI source never disappears from
        the switcher just because its look changed."""
        self.settings = settings
        if not settings["enabled"]:
            await self.stop()
        elif not self.running:
            await self.start()
        else:
            self._proc.stdin.write(self._config().encode() + b"\n")

    async def start(self) -> None:
        if self.running:
            return
        # Anything that stops it starting also switches it back off, so the
        # page shows the reason beside a button that still says "turn on".
        library = find_library()
        self.error = NOT_INSTALLED if library is None else \
            await asyncio.get_running_loop().run_in_executor(None, _ensure_built)
        if self.error:
            self.settings["enabled"] = False
            return
        try:
            self._proc = await asyncio.create_subprocess_exec(
                str(BINARY), "--lib", library, "--name", SOURCE_NAME,
                "--config", self._config(),
                stdin=asyncio.subprocess.PIPE, stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.STDOUT, env=child_env())
        except OSError as exc:
            self.error = f"could not start ndi_helper: {exc}"
            self.settings["enabled"] = False
            return
        self.running = True
        self._task = asyncio.create_task(self._read_output())
        print(f"[ndi] output on: {self.settings['width']}x{self.settings['height']} "
              f"{self.settings['key']} at {self.settings['fps']}")

    async def _read_output(self) -> None:
        proc = self._proc
        try:
            async for raw in proc.stdout:
                line = raw.decode("utf-8", "replace").rstrip()
                if line.startswith("error: "):
                    self.error = line[7:]
                elif line == "receiver connected":
                    self.receivers = True
                elif line == "no receivers":
                    self.receivers = False
                if line:
                    print(f"[ndi] {line}")
        finally:
            code = await proc.wait()
            self.running = self.receivers = False
            self._proc = None
            # Exit 2 is the helper saying why it cannot run (see die() there);
            # anything else while still wanted is a crash, so bring it back.
            if code == 2:
                self.settings["enabled"] = False
            elif self.settings["enabled"]:
                self.error = f"ndi_helper stopped unexpectedly (code {code}); restarting"
                print(f"[ndi] {self.error}")
                await asyncio.sleep(3.0)
                if self.settings["enabled"] and not self.running:
                    await self.start()

    async def stop(self) -> None:
        self.settings["enabled"] = False
        self.error = None
        proc, task = self._proc, self._task
        if proc is not None:
            proc.stdin.close()          # the helper exits when its stdin closes
            try:
                await asyncio.wait_for(proc.wait(), timeout=3.0)
            except asyncio.TimeoutError:
                proc.kill()
            print("[ndi] output off")
        if task is not None and task is not asyncio.current_task():
            await asyncio.gather(task, return_exceptions=True)
        self._task = None

    def status(self) -> dict:
        return {**self.settings, "running": self.running, "receivers": self.receivers,
                "installed": find_library() is not None, "error": self.error,
                "download_url": DOWNLOAD_URL, "rates": list(RATES)}
