from __future__ import annotations

import pytest

from pipeline.prose_metadata_validation import (
    ProseMetadataLeakageError,
    find_production_note_leakage,
    validate_no_production_notes,
)


def _section(*texts: str) -> dict:
    return {
        "narrative_blocks": [
            {
                "block_id": f"block-{index}",
                "type": "dialogue",
                "text": text,
                "speaker_id": "c001",
            }
            for index, text in enumerate(texts, start=1)
        ]
    }


def test_prose_metadata_validator_rejects_japanese_production_notes() -> None:
    section = _section(
        "（現場の制約をもとにした創作上の再構成。）「今月の話です」",
        "これは記録された発言そのものではありません。「進めよう」",
        "その言葉は理念の表明だったと再構成できる。",
        (
            "以下のやり取りは、提示資料に逐語記録が残る発言の引用"
            "ではなく、当事者視点の再構成である。"
        ),
    )

    issues = find_production_note_leakage(section)

    assert [issue.block_id for issue in issues] == [
        "block-1",
        "block-2",
        "block-3",
        "block-4",
    ]
    with pytest.raises(
        ProseMetadataLeakageError,
        match="production_note_leakage",
    ):
        validate_no_production_notes(section)


def test_prose_metadata_validator_accepts_natural_dramatized_dialogue() -> None:
    section = _section(
        "「成長の話ではなく、今月の作業時間の話です」",
        "彼は工程表を閉じた。答えはまだ出ていなかった。",
        "会社は開発組織を再構成し、担当部署を三つに分けた。",
    )

    validate_no_production_notes(section)
