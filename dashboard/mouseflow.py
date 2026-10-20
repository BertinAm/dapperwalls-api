"""Mouseflow (heatmaps and session recordings) data for the owner's dashboard.

The website loads Mouseflow's tracking script for visitors who accept the
cookie banner. This module reads the results back through Mouseflow's REST API
(https://api-docs.mouseflow.com/) so the dashboard can list recent recordings
and the pages people look at most, with links into Mouseflow for the replays
and heatmaps themselves.

Configured with environment variables, all optional; without them the
dashboard shows how to connect Mouseflow instead:

    MOUSEFLOW_EMAIL        the Mouseflow login email (basic auth user)
    MOUSEFLOW_API_KEY      Settings > API keys in Mouseflow (basic auth password)
    MOUSEFLOW_WEBSITE_ID   the website's id (also in the tracking code URL)
    MOUSEFLOW_REGION       "eu" (default) or "us", the account's datacentre
"""
import base64
import json
import logging
import urllib.error
import urllib.parse
import urllib.request
from datetime import timedelta

from django.conf import settings
from django.core.cache import cache
from django.utils import timezone

log = logging.getLogger(__name__)

CACHE_SECONDS = 600
TIMEOUT = 8


def config():
    email = getattr(settings, "MOUSEFLOW_EMAIL", "")
    key = getattr(settings, "MOUSEFLOW_API_KEY", "")
    website = getattr(settings, "MOUSEFLOW_WEBSITE_ID", "")
    region = getattr(settings, "MOUSEFLOW_REGION", "eu")
    if not (email and key and website):
        return None
    return {"email": email, "key": key, "website": website, "region": "us" if region == "us" else "eu"}


class MouseflowError(Exception):
    pass


def _get(cfg, path, params):
    base = f"https://api-{cfg['region']}.mouseflow.com"
    url = f"{base}/websites/{urllib.parse.quote(cfg['website'], safe='')}{path}?{urllib.parse.urlencode(params)}"
    token = base64.b64encode(f"{cfg['email']}:{cfg['key']}".encode()).decode()
    req = urllib.request.Request(url, headers={"Authorization": f"Basic {token}", "Accept": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=TIMEOUT) as resp:  # noqa: S310 (fixed https host)
            return json.loads(resp.read().decode("utf-8"))
    except urllib.error.HTTPError as exc:
        raise MouseflowError(f"Mouseflow returned {exc.code}") from exc
    except (urllib.error.URLError, TimeoutError, ValueError) as exc:
        raise MouseflowError("Mouseflow could not be reached") from exc


def _num(value, default=0):
    try:
        return float(value)
    except (TypeError, ValueError):
        return default


def _recording(r):
    return {
        "id": str(r.get("id", ""))[:64],
        "created": r.get("created"),
        "duration_s": round(_num(r.get("duration")) / 1000),
        "engagement_s": round(_num(r.get("engagementTime")) / 1000),
        "pages": int(_num(r.get("pages"))),
        "device": str(r.get("device") or "")[:20],
        "country": str(r.get("country") or "")[:2].upper(),
        "city": str(r.get("city") or "")[:80],
        "entry_page": str(r.get("entryPage") or r.get("entry") or "")[:300],
        "referrer": str(r.get("referrer") or "")[:300],
        "friction": round(_num(r.get("friction")), 1),
        "watch_url": _https(r.get("playbackUrl")),
    }


def _page(p):
    return {
        "url": str(p.get("displayUrl") or p.get("uri") or "")[:300],
        "title": str(p.get("title") or "")[:200],
        "views": int(_num(p.get("views"))),
        "visit_time_s": round(_num(p.get("visitTime")) / 1000),
        "engagement_s": round(_num(p.get("engagementTime")) / 1000),
        "clicks": round(_num(p.get("clicks")), 1),
        "scroll_pct": round(_num(p.get("scroll"))),
        "exits": int(_num(p.get("exit"))),
    }


def _https(url):
    """Only pass through https links into Mouseflow's own app."""
    url = str(url or "")
    host = urllib.parse.urlsplit(url).hostname or ""
    return url if url.startswith("https://") and (host == "mouseflow.com" or host.endswith(".mouseflow.com")) else ""


def behaviour(days):
    """Recordings and page stats for the last `days` days, cached for 10 minutes."""
    cfg = config()
    if cfg is None:
        return {"configured": False}
    cache_key = f"mouseflow:{cfg['website']}:{days}"
    cached = cache.get(cache_key)
    if cached is not None:
        return cached

    today = timezone.localdate()
    dates = {"fromdate": (today - timedelta(days=days - 1)).isoformat(), "todate": (today + timedelta(days=1)).isoformat()}
    try:
        rec = _get(cfg, "/recordings", {**dates, "limit": 25})
        pages = _get(cfg, "/pagelist", {**dates, "limit": 15})
    except MouseflowError as exc:
        log.warning("Mouseflow API: %s", exc)
        return {"configured": True, "error": "Mouseflow didn't respond. Try again in a few minutes."}

    recordings = [_recording(r) for r in (rec.get("recordings") or [])][:25]
    page_rows = [_page(p) for p in (pages.get("pages") if isinstance(pages, dict) else pages) or []][:15]
    durations = [r["duration_s"] for r in recordings if r["duration_s"]]
    devices = {}
    for r in recordings:
        if r["device"]:
            devices[r["device"]] = devices.get(r["device"], 0) + 1
    data = {
        "configured": True,
        "total_recordings": int(_num(rec.get("count"), len(recordings))),
        "avg_duration_s": round(sum(durations) / len(durations)) if durations else 0,
        "avg_pages": round(sum(r["pages"] for r in recordings) / len(recordings), 1) if recordings else 0,
        "devices": [{"device": k, "value": v} for k, v in sorted(devices.items(), key=lambda kv: -kv[1])],
        "recordings": recordings,
        "pages": sorted(page_rows, key=lambda p: -p["views"]),
        "app_url": f"https://app.mouseflow.com/websites/{urllib.parse.quote(cfg['website'], safe='')}",
    }
    cache.set(cache_key, data, CACHE_SECONDS)
    return data
