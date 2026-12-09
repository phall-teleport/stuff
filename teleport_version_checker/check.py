#!/usr/bin/env python3
"""Announce new Teleport releases to a Discord webhook.

A trimmed-down port of the new-release watch in gravitational/cve-tracker
(reporter/scan.py `_new_tag_check` + `_notify_new_tags`). Instead of
comparing against a scan cache, it compares the registry's production tags
against a small state file of tags already seen.

Tags are discovered straight from the public ECR registry (OCI v2 API), so
enterprise releases without a GitHub release are still caught.

Stdlib only. Environment:
  DISCORD_WEBHOOK_URL  webhook to post to (if unset, prints only)
  IMAGES               space-separated image refs (default: cve-tracker's four)
  MAJOR_VERSIONS       space-separated majors to watch, e.g. "18 19" (default: all)
  STATE_FILE           JSON file of seen tags (default: teleport_version_checker/state/seen_tags.json)

An image with no recorded history (first run, or newly added) is seeded
silently, so the channel isn't flooded with every historical release.

Exit codes: 0 ok (with or without new tags), 1 webhook post failed,
2 no tags could be resolved for any image.
"""

from __future__ import annotations

import http.client
import json
import os
import re
import ssl
import sys
import time
import urllib.parse
from collections.abc import Sequence
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

# Same image set cve-tracker scans (reporter/config.yaml).
DEFAULT_IMAGES = " ".join(
    f"public.ecr.aws/gravitational/{name}"
    for name in (
        "teleport-ent-distroless",
        "tbot-distroless",
        "teleport-operator",
        "teleport-plugin-event-handler",
    )
)
PRODUCTION_TAG = re.compile(r"^v?[0-9]+\.[0-9.]+$")  # same rule as cve-tracker
USER_AGENT = "teleport-version-checker/1.0"
TIMEOUT = 20


RETRYABLE = {429, 500, 502, 503, 504}


class HTTPError(Exception):
    def __init__(self, status: int, url: str, body: bytes):
        super().__init__(f"HTTP {status} from {url}: {body[:200]!r}")
        self.status = status


def _https(method: str, url: str, headers: dict | None = None, body: bytes | None = None):
    """One HTTPS request via http.client — HTTPS-only by construction.

    Returns (status, headers, body). Rejects any non-https URL.
    """
    parts = urllib.parse.urlsplit(url)
    if parts.scheme != "https" or not parts.hostname:
        raise ValueError(f"refusing non-https URL: {url!r}")
    path = parts.path or "/"
    if parts.query:
        path += "?" + parts.query
    conn = http.client.HTTPSConnection(parts.hostname, parts.port or 443, timeout=TIMEOUT)
    try:
        conn.request(method, path, body=body, headers={"User-Agent": USER_AGENT, **(headers or {})})
        resp = conn.getresponse()
        return resp.status, resp.headers, resp.read()
    finally:
        conn.close()


def _get(url: str, headers: dict | None = None, attempts: int = 5):
    """GET JSON with retry/backoff for 429/5xx (public.ecr.aws rate-limits anon)."""
    redirects = 0
    attempt = 0
    while True:
        last = attempt + 1 >= attempts
        try:
            status, resp_headers, body = _https("GET", url, headers)
        except OSError as exc:  # connection errors, timeouts, TLS
            # A cert failure is permanent; retrying won't help.
            if last or isinstance(exc, ssl.SSLCertVerificationError):
                raise
            time.sleep(1.5 * 2**attempt)
            attempt += 1
            continue
        if status in (301, 302, 303, 307, 308) and redirects < 5:
            # http.client doesn't follow redirects (e.g. ECR /token -> /token/).
            # urljoin keeps us on https; _https rejects anything else.
            url = urllib.parse.urljoin(url, resp_headers.get("Location") or "")
            redirects += 1
            continue
        if 200 <= status < 300:
            try:
                return json.loads(body), resp_headers
            except json.JSONDecodeError as exc:
                raise ValueError(f"non-JSON response from {url}: {body[:200]!r}") from exc
        if status not in RETRYABLE or last:
            raise HTTPError(status, url, body)
        retry_after = resp_headers.get("Retry-After") or ""
        time.sleep(float(retry_after) if retry_after.isdigit() else 1.5 * 2**attempt)
        attempt += 1


def list_production_tags(image: str) -> list[str]:
    registry, repo = image.split("/", 1)
    query = urllib.parse.urlencode(
        {"service": registry, "scope": f"repository:{repo}:pull"}
    )
    token = _get(f"https://{registry}/token?{query}")[0].get("token")
    headers = {"Authorization": f"Bearer {token}"} if token else {}

    tags: list[str] = []
    # ECR's default page is tiny (~25 tags, ~3s each); n=1000 cuts ~20 round
    # trips to one or two. The Link header still drives any further pages.
    url: str | None = f"https://{registry}/v2/{repo}/tags/list?n=1000"
    while url:
        data, resp_headers = _get(url, headers)
        tags.extend(data.get("tags") or [])
        url = None
        for part in (resp_headers.get("Link") or "").split(","):
            if 'rel="next"' in part:
                next_url = part.split(";")[0].strip().lstrip("<").rstrip(">")
                if next_url.startswith("/"):
                    next_url = f"https://{registry}{next_url}"
                url = next_url
    return [t for t in tags if PRODUCTION_TAG.match(t)]


def _version_key(tag: str) -> tuple[int, ...]:
    return tuple(int(p) for p in tag.lstrip("v").split(".") if p.isdigit())


def _release_url(tag: str) -> str | None:
    """Return the GitHub release page for *tag*, or None if it doesn't exist.

    Enterprise-only builds (e.g. 18.11.16) land on ECR with no public GitHub
    release, so linking blindly would 404. A HEAD on the github.com page (not
    the API) avoids the 60/hour unauthenticated API rate limit. Any error is
    treated as "no link" — the announcement matters more than the link.
    """
    url = f"https://github.com/gravitational/teleport/releases/tag/v{tag.lstrip('v')}"
    try:
        status, _, _ = _https("HEAD", url)
    except OSError:
        return None
    return url if status == 200 else None


def notify(new: list[str]) -> bool:
    webhook = os.environ.get("DISCORD_WEBHOOK_URL")
    if not webhook:
        print("DISCORD_WEBHOOK_URL not set; skipping notification.")
        return True

    # One lookup per version, not per image (a release lands on all four).
    releases = {tag: _release_url(tag) for tag in {t.rpartition(":")[2] for t in new}}

    lines = []
    for t in new:
        repo, _, tag = t.rpartition(":")
        image = repo.split("/")[-1]
        line = f"🆕 **{image}:{tag}**"
        if releases[tag]:
            line += f" — [release notes]({releases[tag]})"
        lines.append(line)

    embed = {
        "title": "🆕 New Teleport release detected",
        "description": "\n".join(lines)[:4000],  # Discord embed limit is 4096
        "color": 0x74C0FC,
        "footer": {"text": "Teleport version checker"},
    }
    payload = json.dumps({"embeds": [embed]}, ensure_ascii=False).encode()
    try:
        status, _, body = _https(
            "POST", webhook, {"Content-Type": "application/json"}, payload
        )
        if not 200 <= status < 300:
            raise HTTPError(status, "Discord webhook", body)
    except Exception as exc:
        print(f"Discord notification failed: {exc}", file=sys.stderr)
        return False
    print("Discord notification sent.")
    return True


def main() -> int:
    images = (os.environ.get("IMAGES") or DEFAULT_IMAGES).split()
    majors = set((os.environ.get("MAJOR_VERSIONS") or "").split())
    state_path = Path(os.environ.get("STATE_FILE") or "teleport_version_checker/state/seen_tags.json")

    try:
        seen = set(json.loads(state_path.read_text()))
    except (FileNotFoundError, json.JSONDecodeError):
        seen = set()

    resolved = _scan_images(images, majors, seen)
    if resolved is None:
        print("No tags could be resolved for any image.", file=sys.stderr)
        return 2
    current, new = resolved

    if not new:
        print("No new tags.")
    else:
        for t in new:
            print(f"NEW {t}")
        if not notify(new):
            # Don't record them, so the next run retries the announcement.
            return 1

    state_path.parent.mkdir(parents=True, exist_ok=True)
    state_path.write_text(json.dumps(sorted(seen | set(current)), indent=0))
    return 0


def _scan_images(
    images: Sequence[str], majors: set[str], seen: set[str]
) -> tuple[list[str], list[str]] | None:
    """Return (all current refs, unannounced refs), or None if nothing resolved."""
    # Each image pages through ~17k tags at ~3s/1000, so fetch concurrently.
    with ThreadPoolExecutor(max_workers=len(images) or 1) as pool:
        futures = {img: pool.submit(list_production_tags, img) for img in images}

    current: list[str] = []
    new: list[str] = []
    resolved_any = False
    for image, future in futures.items():
        try:
            tags = future.result()
        except Exception as exc:
            print(f"Could not list tags for {image}: {exc}", file=sys.stderr)
            continue
        resolved_any = resolved_any or bool(tags)
        if majors:
            tags = [t for t in tags if t.lstrip("v").split(".")[0] in majors]
        refs = [f"{image}:{t}" for t in sorted(tags, key=_version_key)]
        current.extend(refs)
        # An image with no history (first run, or newly added to IMAGES) is
        # seeded silently rather than announcing every historical release.
        if not any(s.startswith(f"{image}:") for s in seen):
            print(f"{image}: {len(refs)} production tags (seeding, no alert)")
            continue
        fresh = [r for r in refs if r not in seen]
        print(f"{image}: {len(refs)} production tags, {len(fresh)} new")
        new.extend(fresh)

    return (current, new) if resolved_any else None


if __name__ == "__main__":
    sys.exit(main())
