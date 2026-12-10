"""Keyword tags from config/tagging_rules.yaml (condition, content type). Headings are checked first."""
import re

import yaml

from .. import config
from ..util import normalize_text


def _matcher(keyword: str) -> re.Pattern:
    kw = normalize_text(keyword).lower()
    prefix = kw.endswith("*")
    kw = kw.rstrip("*")
    if kw.isascii():
        return re.compile(r"(?<![a-z0-9])" + re.escape(kw) + ("" if prefix else r"(?![a-z0-9])"))
    return re.compile(re.escape(kw))


def load_rules() -> dict:
    with open(config.CONFIG_DIR / "tagging_rules.yaml", encoding="utf-8") as f:
        raw = yaml.safe_load(f) or {}
    return {field: [(v, [_matcher(k) for k in kws or []]) for v, kws in (values or {}).items()]
            for field, values in raw.items()}


def _matches(rules: dict, field: str, text: str) -> list[str]:
    return [v for v, pats in rules.get(field, []) if any(p.search(text) for p in pats)]


def tag(chunk: dict, rules: dict) -> dict:
    heading, body = chunk["heading_path"].lower(), chunk["text"].lower()
    conditions = _matches(rules, "condition", heading) or _matches(rules, "condition", body)
    content = _matches(rules, "content_type", body)
    return {"condition": conditions,
            "content_type": content[0] if content else ("reference_table" if chunk["kind"] == "table" else "guidance"),
            "tagged_by": "rules"}
