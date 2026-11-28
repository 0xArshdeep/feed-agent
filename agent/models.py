"""Core data types and normalization used for dedupe."""

from __future__ import annotations

import hashlib
import re
import unicodedata
from datetime import datetime
from typing import Literal
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit

from pydantic import BaseModel, ConfigDict, Field, computed_field

TRACKING_PARAMS = re.compile(r"^(utm_\w+|fbclid|gclid|mc_cid|mc_eid|ref|ref_src)$", re.I)
MIN_TITLE_CHARS_FOR_HASH = 12


def normalize_url(url: str) -> str:
    """Canonical form for dedupe: lowercase scheme/host, no fragment, no tracking params,
    no default port, no trailing slash on the path."""
    parts = urlsplit(url.strip())
    scheme = parts.scheme.lower()
    host = (parts.hostname or "").lower().rstrip(".").removeprefix("www.")
    port = parts.port
    if port and not ((scheme == "http" and port == 80) or (scheme == "https" and port == 443)):
        host = f"{host}:{port}"
    query = urlencode(
        sorted(
            (k, v)
            for k, v in parse_qsl(parts.query, keep_blank_values=True)
            if not TRACKING_PARAMS.match(k)
        )
    )
    path = parts.path.rstrip("/") or "/"
    return urlunsplit((scheme, host, path, query, ""))


def normalize_title(title: str) -> str:
    text = unicodedata.normalize("NFKC", title).casefold()
    text = re.sub(r"[^\w\s]", " ", text)
    return re.sub(r"\s+", " ", text).strip()


def title_hash(title: str) -> str | None:
    """Hash of the normalized title, or None if the title is too short to be distinctive."""
    norm = normalize_title(title)
    if len(norm) < MIN_TITLE_CHARS_FOR_HASH:
        return None
    return hashlib.sha256(norm.encode("utf-8")).hexdigest()


class Item(BaseModel):
    model_config = ConfigDict(frozen=True)

    source: str
    url: str
    title: str
    published: datetime | None = None
    summary: str = ""

    @computed_field  # type: ignore[prop-decorator]
    @property
    def url_norm(self) -> str:
        return normalize_url(self.url)

    @computed_field  # type: ignore[prop-decorator]
    @property
    def id(self) -> str:
        return hashlib.sha256(self.url_norm.encode("utf-8")).hexdigest()[:16]

    @computed_field  # type: ignore[prop-decorator]
    @property
    def title_hash(self) -> str | None:
        return title_hash(self.title)


Topic = Literal["AI security", "secrets & identity", "building with AI"]


class Score(BaseModel):
    """Structured scoring output for one item. Totals range 3-15."""

    model_config = ConfigDict(extra="forbid")

    topic: Topic
    relevance: int = Field(ge=1, le=5, strict=True)
    substance: int = Field(ge=1, le=5, strict=True)
    topic_fit: int = Field(ge=1, le=5, strict=True)
    reason: str = Field(min_length=1, max_length=300)

    @property
    def total(self) -> int:
        return self.relevance + self.substance + self.topic_fit
