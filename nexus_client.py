"""Send a payload to Nexus (stand-in for server/nexus/client.ts).

The real client was not available, so this is a minimal adapter: it POSTs
{"rows": [...]} as JSON to NEXUS_PUSH_URL (optional bearer token in
NEXUS_PUSH_TOKEN) and reports ok only for an HTTP 2xx. Without NEXUS_PUSH_URL it
refuses to push, so a plate can never be marked Stored without a real push.
Replace push() with the real client when its contract is known.
"""
from __future__ import annotations

import json
import os
import urllib.error
import urllib.request


def configured() -> bool:
    return bool(os.environ.get("NEXUS_PUSH_URL", "").strip())


def push(rows: list[dict], timeout: int = 60) -> dict:
    """Return {"ok": bool, "error": str | None, "detail": str}."""
    url = os.environ.get("NEXUS_PUSH_URL", "").strip()
    if not url:
        return {"ok": False, "error": "Nexus push is not configured (set NEXUS_PUSH_URL in .env).",
                "detail": ""}
    headers = {"Content-Type": "application/json"}
    token = os.environ.get("NEXUS_PUSH_TOKEN", "").strip()
    if token:
        headers["Authorization"] = f"Bearer {token}"
    req = urllib.request.Request(url, data=json.dumps({"rows": rows}).encode("utf-8"),
                                 headers=headers, method="POST")
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            body = resp.read().decode("utf-8", "replace")[:500]
            return {"ok": 200 <= resp.status < 300, "error": None, "detail": body}
    except urllib.error.HTTPError as e:
        return {"ok": False, "error": f"Nexus returned HTTP {e.code}: {e.read().decode('utf-8', 'replace')[:300]}",
                "detail": ""}
    except Exception as e:  # noqa: BLE001
        return {"ok": False, "error": f"Nexus push failed: {e}", "detail": ""}
