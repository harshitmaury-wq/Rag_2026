"""Post-generation citation extraction and verification against retrieved evidence."""

from __future__ import annotations

import re
from typing import Any

_BRACKET_RE = re.compile(r"[\[【]([^\]】]+)[\]】]")
_SINGLE_CITE_RE = re.compile(r"(DOC|SQL|LOG|EMAIL|SLACK):\s*([^,\]】;]+)")


def extract_citations(text: str) -> list[str]:
    """Extract ordered unique citation tags, supporting both single and comma-grouped brackets."""
    seen: set[str] = set()
    found: list[str] = []
    for bracket_match in _BRACKET_RE.finditer(text or ""):
        inner = bracket_match.group(1)
        for match in _SINGLE_CITE_RE.finditer(inner):
            normalized = f"[{match.group(1)}: {match.group(2).strip()}]"
            if normalized not in seen:
                seen.add(normalized)
                found.append(normalized)
    return found


def verify_citations(
    answer_text: str, collected_citations: set[str]
) -> dict[str, Any]:
    """Check which citations in the final answer were backed by tool outputs."""
    cited = extract_citations(answer_text)
    verified: list[str] = []
    unverified: list[str] = []

    for c in cited:
        if c in collected_citations:
            verified.append(c)
        else:
            unverified.append(c)

    total = len(cited)
    score = (len(verified) / total * 100.0) if total > 0 else 100.0
    return {
        "total_cited": total,
        "verified_count": len(verified),
        "unverified_count": len(unverified),
        "verified_citations": verified,
        "unverified_citations": unverified,
        "grounding_pct": round(score, 1),
    }
