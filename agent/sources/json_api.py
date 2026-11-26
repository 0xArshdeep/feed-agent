"""JSON sources: CISA KEV, GitHub Advisory Database, Hacker News (Algolia)."""

from __future__ import annotations

import json
from datetime import UTC, datetime

from agent.models import Item
from agent.text import clean_ws

SUMMARY_CHARS = 1500


def _ts(value: str | None) -> datetime | None:
    if not value:
        return None
    try:
        dt = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return None
    return dt if dt.tzinfo else dt.replace(tzinfo=UTC)


def parse_kev(body: bytes, source_id: str, since: datetime) -> list[Item]:
    """KEV entries added since ``since``. dateAdded is a date, read as midnight UTC."""
    items: list[Item] = []
    for v in json.loads(body).get("vulnerabilities", []):
        added = _ts(v.get("dateAdded"))
        cve = v.get("cveID", "")
        if (
            not cve
            or added is None
            or added < since.replace(hour=0, minute=0, second=0, microsecond=0)
        ):
            continue
        title = clean_ws(
            f"{cve}: {v.get('vendorProject', '')} {v.get('product', '')} - "
            f"{v.get('vulnerabilityName', '')}"
        )
        summary = clean_ws(
            f"{v.get('shortDescription', '')} Required action: {v.get('requiredAction', '')} "
            f"Known ransomware use: {v.get('knownRansomwareCampaignUse', 'Unknown')}."
        )[:SUMMARY_CHARS]
        items.append(
            Item(
                source=source_id,
                url=f"https://nvd.nist.gov/vuln/detail/{cve}",
                title=title,
                published=added,
                summary=summary,
            )
        )
    return items


def parse_ghsa(body: bytes, source_id: str, since: datetime) -> list[Item]:
    items: list[Item] = []
    for a in json.loads(body):
        published = _ts(a.get("published_at"))
        url = a.get("html_url")
        if not url or published is None or published < since:
            continue
        packages = sorted(
            {
                f"{(v.get('package') or {}).get('ecosystem', '')}:"
                f"{(v.get('package') or {}).get('name', '')}"
                for v in a.get("vulnerabilities") or []
            }
        )
        ghsa_id = a.get("ghsa_id", "")
        title = clean_ws(f"{ghsa_id} ({a.get('severity', 'unknown')}): {a.get('summary', '')}")
        summary = clean_ws(
            f"Packages: {', '.join(packages) or 'n/a'}. CVE: {a.get('cve_id') or 'none'}. "
            f"{a.get('description') or ''}"
        )[:SUMMARY_CHARS]
        items.append(
            Item(source=source_id, url=url, title=title, published=published, summary=summary)
        )
    return items


def parse_hn_algolia(body: bytes, source_id: str, since: datetime) -> list[Item]:
    """Front-page stories created since ``since``. The item URL is the linked article,
    or the HN discussion for text posts."""
    items: list[Item] = []
    for h in json.loads(body).get("hits", []):
        created = _ts(h.get("created_at"))
        title = clean_ws(h.get("title") or "")
        story_id = h.get("objectID") or h.get("story_id")
        if not title or not story_id or created is None or created < since:
            continue
        discussion = f"https://news.ycombinator.com/item?id={story_id}"
        items.append(
            Item(
                source=source_id,
                url=h.get("url") or discussion,
                title=title,
                published=created,
                summary=f"HN discussion: {discussion} ({h.get('points', 0)} points)",
            )
        )
    return items
