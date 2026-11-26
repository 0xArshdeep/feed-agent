"""Load and validate config/settings.yaml."""

from __future__ import annotations

from pathlib import Path

import yaml
from pydantic import BaseModel, ConfigDict, Field

REPO_ROOT = Path(__file__).resolve().parent.parent
DEFAULT_SETTINGS = REPO_ROOT / "config" / "settings.yaml"


class _Strict(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)


class Models(_Strict):
    prefilter: str
    scoring: str
    brief: str


class Collect(_Strict):
    lookback_hours: int = Field(gt=0)


class Brief(_Strict):
    max_items: int = Field(gt=0)
    min_total_score: int = Field(ge=3, le=15)


class Limits(_Strict):
    max_items_collected: int = Field(gt=0)
    max_items_prefiltered: int = Field(gt=0)
    max_items_scored: int = Field(gt=0)
    max_fetches: int = Field(gt=0)
    max_primary_fetches: int = Field(ge=0)
    max_tokens: int = Field(gt=0)
    max_response_bytes: int = Field(gt=0)
    max_redirects: int = Field(ge=0)
    request_timeout_seconds: float = Field(gt=0)


class Paths(_Strict):
    out_dir: Path
    logs_dir: Path
    data_dir: Path


class Settings(_Strict):
    models: Models
    collect: Collect
    brief: Brief
    limits: Limits
    paths: Paths


def load_settings(path: Path = DEFAULT_SETTINGS) -> Settings:
    with path.open(encoding="utf-8") as fh:
        return Settings.model_validate(yaml.safe_load(fh))
