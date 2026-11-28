"""Parent side of the pack browser rung.

The pack (``D:\\Hermes\\browser-pack`` by default, override with
``NETCRAWLER_PACK_HOME``) is a separate project that owns a real Chrome, a session
store and a repeater. This module is the only place netcrawler touches it, and it
touches it the same way ``core/browser.py`` touches Playwright: one JSON request in,
one JSON response out, hard deadline, disposable child.

Why a subprocess and not an import:
  * a hung browser or a wedged devtools socket must not hang an agent turn
  * CDP work is blocking socket I/O; a child keeps it off the session's thread
  * nothing leaks between calls: fresh profile, fresh port, fresh process
"""

from __future__ import annotations

import json
import logging
import os
import subprocess
import sys
from pathlib import Path
from typing import Any, Optional

logger = logging.getLogger("netcrawler.pack")

_WORKER = Path(__file__).resolve().parent.parent / "pack_worker.py"


def pack_home() -> str:
    return os.environ.get("NETCRAWLER_PACK_HOME") or r"D:\Hermes\browser-pack"


def available() -> tuple[bool, str]:
    """True when the pack project is present. No browser launch, no network."""
    home = Path(pack_home())
    missing = [name for name in ("base_spine.py", "session.py", "repeater.py")
               if not (home / name).is_file()]
    if missing:
        return False, (f"pack not found at {home} (missing {', '.join(missing)}); "
                       f"set NETCRAWLER_PACK_HOME")
    return True, ""


def call(payload: dict[str, Any], timeout_s: Optional[float] = None) -> dict[str, Any]:
    """Run one op in the pack worker. Never raises for worker-side failures."""
    ok, reason = available()
    if not ok:
        return {"ok": False, "error": {"code": "pack_unavailable", "message": reason}}

    env = dict(os.environ)
    env["NETCRAWLER_PACK_HOME"] = pack_home()
    env.pop("PYTHONPATH", None)          # keep the child on its own import path
    budget = float(timeout_s or 90)
    try:
        completed = subprocess.run(
            [sys.executable, str(_WORKER)],
            input=json.dumps(payload),
            capture_output=True,
            text=True,
            timeout=budget,
            env=env,
            cwd=str(Path(pack_home())),
        )
    except subprocess.TimeoutExpired:
        return {"ok": False,
                "error": {"code": "timeout", "message": f"pack worker exceeded {budget}s"}}
    except OSError as exc:
        return {"ok": False,
                "error": {"code": "spawn_failed", "message": f"{type(exc).__name__}: {exc}"}}

    stdout = (completed.stdout or "").strip()
    if not stdout:
        stderr = (completed.stderr or "").strip()[-800:]
        return {"ok": False,
                "error": {"code": "no_output",
                          "message": f"worker produced nothing (exit {completed.returncode}): {stderr}"}}
    try:
        return json.loads(stdout.splitlines()[-1])
    except ValueError:
        return {"ok": False,
                "error": {"code": "bad_output",
                          "message": f"worker output was not json: {stdout[:400]}"}}


# ---------------------------------------------------------------- convenience

def render(url: str, *, session: str = "", headless: bool = True,
           max_flows: int = 120, timeout_s: float = 90) -> dict[str, Any]:
    return call({"op": "render", "url": url, "session": session,
                 "headless": headless, "max_flows": max_flows}, timeout_s)


def session_list() -> dict[str, Any]:
    return call({"op": "session_list"}, 60)


def session_capture(url: str, *, label: str = "", wait_s: float = 3.0,
                    timeout_s: float = 90) -> dict[str, Any]:
    return call({"op": "session_capture", "url": url, "label": label,
                 "wait_s": wait_s}, timeout_s)


def session_show(session_id: str) -> dict[str, Any]:
    return call({"op": "session_show", "id": session_id}, 60)


def session_fork(session_id: str, url: str = "", *, timeout_s: float = 90) -> dict[str, Any]:
    return call({"op": "session_fork", "id": session_id, "url": url}, timeout_s)


def session_lineage(session_id: str) -> dict[str, Any]:
    return call({"op": "session_lineage", "id": session_id}, 60)


def replay_send(**kwargs: Any) -> dict[str, Any]:
    payload = {"op": "replay_send"}
    payload.update(kwargs)
    return call(payload, float(kwargs.get("timeout_s") or 60) + 20)


def replay_diff(a: int, b: int) -> dict[str, Any]:
    return call({"op": "replay_diff", "a": a, "b": b}, 60)
