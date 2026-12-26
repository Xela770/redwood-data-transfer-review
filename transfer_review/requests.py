"""Request forms: one JSON file each. Checked when loaded, so a broken form fails early."""
from __future__ import annotations

import json

from . import config

NEEDED = {"sharing": ("data", "sender", "recipient", "deal", "safeguards"), "capacity": ("capacity",), "security": ("software", "action")}


def load_all() -> dict[str, dict]:
    out = {}
    for path in sorted(config.REQUESTS.glob("*/*.json")):
        form = json.loads(path.read_text(encoding="utf-8"))
        missing = [k for k in ("id", "kind", "title", "submitted_by", "summary", *NEEDED.get(form.get("kind"), ("kind",))) if k not in form]
        if missing or form["id"] in out or form["id"] != path.stem:
            raise ValueError(f"{path.name}: missing {missing}, or its id is repeated or differs from the file name")
        out[form["id"]] = form
    return out


def get(request_id: str) -> dict:
    return load_all()[request_id]
