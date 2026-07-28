from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Any


PRODUCTION_NOTE_PROMPT_CONTRACT = (
    "\n- Keep factual-versus-dramatized analysis in internal review artifacts "
    "(review_report.findings), never in audience-facing prose. "
    "Never copy a review finding, source-provenance disclaimer, production note, "
    "or source-assessment language into narrative_blocks[].text. In particular, "
    "never prefix dialogue or narration with labels such as 創作上の再構成, "
    "創作上の補助描写, a statement that the words are not a verbatim record, "
    "or an equivalent parenthetical notice.\n"
    "- When undocumented direct speech or interiority needs repair, keep the "
    "review finding but preserve dramatized direct speech and the source block type "
    "by default. A factual-boundary finding alone is not a reason to convert dialogue "
    "to narration, delete the exchange, or add a disclaimer. Remove or soften only "
    "unsupported factual specificity, and use indirect description only when the "
    "unsupported claim cannot otherwise be repaired. Dialogue in a scenario is "
    "dramatization; it does not need a per-line provenance notice. Do not explain "
    "the repair to the audience.\n"
    "- If the source prose already contains a production note, cite that block in "
    "the internal findings and replace the note with natural story prose while "
    "preserving the supported action, meaning, and dramatic function."
)


@dataclass(frozen=True, slots=True)
class ProseMetadataLeakageIssue:
    block_id: str
    marker: str


class ProseMetadataLeakageError(ValueError):
    def __init__(self, issues: list[ProseMetadataLeakageIssue]) -> None:
        self.issues = tuple(issues)
        details = "; ".join(
            (
                "production_note_leakage at "
                f"narrative_blocks[{issue.block_id}].text: "
                f"remove audience-facing production note {issue.marker!r} "
                "while preserving the underlying story content"
            )
            for issue in issues
        )
        super().__init__(
            f"Prose metadata validation failed ({len(issues)} issue(s)): "
            f"{details}"
        )


_PRODUCTION_NOTE_PATTERNS: tuple[tuple[str, re.Pattern[str]], ...] = (
    (
        "parenthetical reconstruction note",
        re.compile(
            r"^[\s\u3000]*[（(][^）)\r\n]{0,240}"
            r"(?:再構成|補助描写)[^）)\r\n]{0,80}[）)]"
        ),
    ),
    (
        "創作上の再構成",
        re.compile(r"創作上の再構成"),
    ),
    (
        "創作上の補助描写",
        re.compile(r"創作上の補助描写"),
    ),
    (
        "source-based reconstruction note",
        re.compile(
            r"(?:以下|ここから|提示資料|史料)[^。！？\r\n]{0,240}"
            r"(?:再構成|補助描写|逐語記録)"
        ),
    ),
    (
        "reconstruction commentary",
        re.compile(
            r"(?:再構成できる|再構成上の補助描写|"
            r"再構成された(?:場面|会話|発言|描写))"
        ),
    ),
    (
        "逐語記録ではない",
        re.compile(
            r"(?:逐語記録|記録された発言|実際の発言)"
            r"(?:そのもの)?(?:では|で)[^。！？]{0,24}(?:ない|ありません)"
        ),
    ),
    (
        "fictional reconstruction",
        re.compile(
            r"\b(?:fictional|creative|dramatized)\s+reconstruction\b",
            re.IGNORECASE,
        ),
    ),
    (
        "not a verbatim record",
        re.compile(
            r"\bnot\s+(?:an?\s+)?(?:exact|verbatim)\s+"
            r"(?:record|quotation|quote|transcript)\b",
            re.IGNORECASE,
        ),
    ),
)


def find_production_note_leakage(
    section: dict[str, Any],
) -> tuple[ProseMetadataLeakageIssue, ...]:
    issues: list[ProseMetadataLeakageIssue] = []
    for index, block in enumerate(section.get("narrative_blocks", [])):
        text = str(block.get("text", ""))
        block_id = str(block.get("block_id") or index)
        for marker, pattern in _PRODUCTION_NOTE_PATTERNS:
            if pattern.search(text):
                issues.append(
                    ProseMetadataLeakageIssue(
                        block_id=block_id,
                        marker=marker,
                    )
                )
                break
    return tuple(issues)


def validate_no_production_notes(section: dict[str, Any]) -> None:
    issues = list(find_production_note_leakage(section))
    if issues:
        raise ProseMetadataLeakageError(issues)
