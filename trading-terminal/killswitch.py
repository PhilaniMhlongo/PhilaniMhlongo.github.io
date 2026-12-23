"""Kill switch, in its own module. Strategy code never imports it (tests/test_paper.py checks).
The state lives in a file so it survives restarts and can be flipped from outside the process.
An unreadable state file counts as engaged: the switch fails closed.

    python killswitch.py status | engage "reason" | release
"""
from __future__ import annotations

import json
import sys
from datetime import datetime, timezone
from pathlib import Path

STATE = Path(__file__).parent / "state" / "killswitch.json"


def status(path: str | Path | None = None) -> dict:
    p = Path(path or STATE)
    if not p.exists():
        return {"engaged": False, "reason": "never engaged", "since": None}
    try:
        s = json.loads(p.read_text())
        return {"engaged": bool(s["engaged"]), "reason": str(s.get("reason", "")), "since": s.get("since")}
    except (ValueError, KeyError, TypeError):
        return {"engaged": True, "reason": "state file unreadable, failing closed", "since": None}


def engaged(path: str | Path | None = None) -> bool:
    return status(path)["engaged"]


def _write(on: bool, reason: str, path: str | Path | None) -> dict:
    p = Path(path or STATE)
    p.parent.mkdir(parents=True, exist_ok=True)
    state = {"engaged": on, "reason": reason, "since": datetime.now(timezone.utc).isoformat(timespec="seconds")}
    p.write_text(json.dumps(state))
    return state


def engage(reason: str, path: str | Path | None = None) -> dict:
    return _write(True, reason, path)


def release(path: str | Path | None = None) -> dict:
    return _write(False, "released by operator", path)


if __name__ == "__main__":
    cmd = sys.argv[1] if len(sys.argv) > 1 else "status"
    if cmd == "engage":
        print(engage(" ".join(sys.argv[2:]) or "engaged by operator"))
    elif cmd == "release":
        print(release())
    else:
        print(status())
