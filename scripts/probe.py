#!/usr/bin/env python3
"""Read-only, direct HTTPS health and feed-delivery checks for smalltennis.ru."""
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
import ipaddress
import json
import math
import os
from pathlib import Path
import re
import secrets
import subprocess
from tempfile import TemporaryDirectory

ORIGIN = "https://smalltennis.ru"
PAGES = {"/": "homepage", "/deploy-version.txt": "marker"}
FEEDS = {"/feeds/picklematch.php": ("PickleMatch", 1000),
         "/feeds/external-events.php": ("ExternalEvents", 400)}
CONTROL = "https://www.cloudflare.com/cdn-cgi/trace"
MSK = timezone(timedelta(hours=3))
PUBLISH_SLOTS = (9, 15, 21)
PUBLISH_GRACE = timedelta(minutes=45)
TIMESTAMP_SLOP = timedelta(minutes=2)
MAX_BODY = 2 * 1024 * 1024


def probe(path, runner=subprocess.run):
    if path not in PAGES and path not in FEEDS:
        raise ValueError("outside monitor scope")
    url = f"{ORIGIN}{path}?uptime={secrets.token_hex(16)}"
    with TemporaryDirectory() as work:
        body = Path(work) / "body"
        headers = Path(work) / "headers"
        try:
            r = runner(
                ["curl", "-q", "--proto", "=https", "--noproxy", "*",
                 "--retry", "0", "--connect-timeout", "4", "--max-time", "8",
                 "--max-filesize", str(MAX_BODY), "--silent", "--show-error",
                 "--header", "Cache-Control: no-cache", "--header", "Pragma: no-cache",
                 "--header", "User-Agent: Mozilla/5.0 (compatible; smalltennis-uptime)",
                 "--dump-header", str(headers), "--output", str(body), "--write-out",
                 "%{http_code} %{ssl_verify_result} %{remote_ip} %{time_appconnect} %{url_effective}",
                 url],
                capture_output=True, check=False, timeout=10,
            )
            if r.returncode:
                return None, f"transport_curl_{r.returncode}"
            code, ssl_status, peer, tls, effective = r.stdout.decode("ascii").split()
            if code != "200":
                return None, "http_" + code if re.fullmatch(r"[1-5][0-9]{2}", code) else "invalid_http"
            seconds = float(tls)
            if (effective != url or ssl_status != "0" or not ipaddress.ip_address(peer).is_global
                    or not math.isfinite(seconds) or not 0 < seconds <= 8):
                return None, "unverified_direct_tls"
            response_headers = headers.read_bytes().decode("iso-8859-1").replace("\r\n", "\n")
            ages = re.findall(r"^Age:[ \t]*([0-9]+)[ \t]*$", response_headers, re.I | re.M)
            if (any(int(age) > 0 for age in ages)
                    or re.search(r"^(?:X-Cache|CF-Cache-Status):[^\n]*\bHIT\b", response_headers, re.I | re.M)):
                return None, "response_cache_hit"
            if not 0 < body.stat().st_size <= MAX_BODY:
                return None, "invalid_body_size"
            return body.read_bytes(), None
        except (OSError, ValueError, UnicodeError, subprocess.TimeoutExpired):
            return None, "transport_or_invalid_response"


def instant(value):
    if not isinstance(value, str) or not re.fullmatch(
        r"[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}(?:\.[0-9]{1,6})?(?:Z|[+-][0-9]{2}:[0-9]{2})",
        value,
    ):
        raise ValueError("RFC 3339 timezone required")
    return datetime.fromisoformat(value.replace("Z", "+00:00")).astimezone(timezone.utc)


def due_slots(now):
    today = now.astimezone(MSK)
    candidates = ((today - timedelta(days=offset)).replace(hour=h, minute=0, second=0, microsecond=0)
                  for offset in (2, 1, 0) for h in PUBLISH_SLOTS)
    return [slot for slot in candidates if now >= slot + PUBLISH_GRACE]


def exact_json(raw):
    def pairs(xs):
        result = {}
        for key, value in xs:
            if key in result:
                raise ValueError("duplicate key")
            result[key] = value
        return result

    def invalid_constant(_):
        raise ValueError("invalid JSON value")

    return json.loads(raw.decode("utf-8"), object_pairs_hook=pairs, parse_constant=invalid_constant)


def feed_status(path, result, now):
    raw, error = result
    if error:
        return {"state": "unverified", "reason": error}
    provider, cap = FEEDS[path]
    try:
        feed = exact_json(raw)
        if (type(feed) is not dict or set(feed) != {"version", "provider", "capturedAt", "events"}
                or type(feed["version"]) is not int or feed["version"] != 1
                or feed["provider"] != provider or not isinstance(feed["events"], list)
                or len(feed["events"]) > cap):
            raise ValueError("wrong feed schema")
        stamp = instant(feed["capturedAt"])
        if stamp > now + timedelta(seconds=30):
            raise ValueError("future capture")
        for event in feed["events"]:
            instant(event["startsAt"])
            if event.get("endsAt"):
                instant(event["endsAt"])
    except (ValueError, KeyError, TypeError, AttributeError):
        return {"state": "invalid", "reason": "invalid_feed_payload"}
    missed = min(2, sum(stamp < due - TIMESTAMP_SLOP for due in due_slots(now)))
    return {"state": ("fresh", "warning", "critical")[missed], "captured_at": stamp.isoformat(),
            "events": len(feed["events"]), "missed": missed}


def page_status(path, result):
    raw, error = result
    if error:
        return {"state": "unverified", "reason": error}
    if path == "/deploy-version.txt":
        parsed = re.fullmatch(rb"[0-9a-f]{40}", raw.strip())
    else:
        body = raw.lower()
        parsed = b"<html" in body and b"propickleball" in body
    return {"state": "verified"} if parsed else {"state": "invalid", "reason": "unexpected_content"}


def egress_control(runner=subprocess.run):
    """Separate a runner-egress problem from an origin outage."""
    try:
        r = runner(["curl", "-q", "--proto", "=https", "--noproxy", "*", "--retry", "0",
                    "--connect-timeout", "4", "--max-time", "8", "--silent", "--show-error",
                    "--output", os.devnull, "--write-out", "%{http_code}", CONTROL],
                   capture_output=True, check=False, timeout=10)
        return r.returncode == 0 and r.stdout.decode("ascii").strip() == "200"
    except (OSError, subprocess.SubprocessError, UnicodeError):
        return False


def evaluate(results, now, control=True):
    pages = {name: page_status(path, results[path]) for path, name in PAGES.items()}
    feeds = {FEEDS[path][0]: feed_status(path, results[path], now) for path in FEEDS}
    availability = "verified" if all(x["state"] == "verified" for x in pages.values()) else "unverified"
    fingerprint = ":".join([availability, *(x["state"] for x in feeds.values())])
    if not control:
        # The runner could not reach a neutral host either: this run says
        # nothing about the origin, so it must not count as evidence.
        fingerprint = "vantage_blocked"
    return {"schema": "smalltennis-uptime-summary/v1", "source": "github_hosted_direct_https",
            "observed_at": now.isoformat(), "egress": "ok" if control else "blocked",
            "availability": availability, "pages": pages, "feeds": feeds, "state": fingerprint}


def main():
    endpoints = [*PAGES, *FEEDS]
    with ThreadPoolExecutor(max_workers=4) as pool:
        results = dict(zip(endpoints, pool.map(probe, endpoints)))
    summary = evaluate(results, datetime.now(timezone.utc), egress_control())
    print(json.dumps(summary, ensure_ascii=False))
    if os.environ.get("GITHUB_OUTPUT"):
        headline = (f"Production с GitHub-раннера: {summary['availability']}"
                    if summary["egress"] == "ok" else
                    "Выход GitHub-раннера заблокирован: вывод о production невозможен")
        details = "\n".join(
            [headline]
            + [f"{name}: {rec['state']}" + (f" ({rec['reason']})" if "reason" in rec else "")
               for name, rec in summary["pages"].items()]
            + [f"{name}: {rec['state']}" + (f" (пропущено окон: {rec['missed']})" if "missed" in rec else "")
               for name, rec in summary["feeds"].items()]
        )
        with open(os.environ["GITHUB_OUTPUT"], "a", encoding="utf-8") as output:
            print(f"state={summary['state']}\ndetails<<END_STATUS\n{details}\nEND_STATUS", file=output)


if __name__ == "__main__":
    main()
