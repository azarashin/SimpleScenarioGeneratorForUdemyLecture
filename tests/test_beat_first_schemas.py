from __future__ import annotations

import copy
import json
from pathlib import Path

import pytest
from jsonschema import Draft202012Validator
from referencing import Registry, Resource

from pipeline.beat_first_validation import validate_beat_first_artifacts
from pipeline.character_interaction_validation import (
    validate_character_interaction_dynamics,
)


SCHEMAS_DIR = Path(__file__).resolve().parent.parent / "schemas"
GOLDEN_EXAMPLES_DIR = (
    Path(__file__).resolve().parent.parent / "examples" / "beat-first"
)


def _registry() -> Registry:
    registry = Registry()
    for path in SCHEMAS_DIR.glob("*.schema.json"):
        contents = json.loads(path.read_text(encoding="utf-8"))
        resource = Resource.from_contents(contents)
        registry = registry.with_resource(path.as_uri(), resource)
        if schema_id := contents.get("$id"):
            registry = registry.with_resource(schema_id, resource)
    return registry


def _validator(schema_name: str) -> Draft202012Validator:
    schema = json.loads((SCHEMAS_DIR / schema_name).read_text(encoding="utf-8"))
    return Draft202012Validator(schema, registry=_registry())


def _golden_example(name: str) -> dict[str, object]:
    return json.loads((GOLDEN_EXAMPLES_DIR / name).read_text(encoding="utf-8"))


@pytest.fixture
def story_requirements() -> dict[str, object]:
    return {
        "title": "担保にした物語",
        "premise": "資金難の制作会社が作品の権利を担保に再建を目指す。",
        "genre": "企業ドラマ",
        "themes": ["創作物を守ることと組織を守ることの衝突"],
        "tone": "現実的で緊張感がある",
        "audience": "成人",
        "requirements": [
            {
                "requirement_id": "req-ip-collateral",
                "category": "required_event",
                "obligation": "must",
                "statement": "銀行が知的財産の担保設定を要求する。",
                "source": {
                    "kind": "input",
                    "reference": "scenario_idea.must_include[0]",
                },
            },
            {
                "requirement_id": "req-no-rescue",
                "category": "forbidden_element",
                "obligation": "must_not",
                "statement": "偶然の資金援助で問題を解決しない。",
                "source": {
                    "kind": "input",
                    "reference": "scenario_idea.must_avoid[0]",
                },
            },
        ],
        "preferences": [
            {
                "preference_id": "pref-chapter-limit",
                "category": "structure",
                "statement": "章数は5章以内が望ましい。",
                "source": {
                    "kind": "user_clarification",
                    "reference": "planning review",
                },
            }
        ],
        "open_issues": [],
    }


@pytest.fixture
def story_beats() -> dict[str, object]:
    return {
        "requirements_title": "担保にした物語",
        "beats": [
            {
                "beat_id": "beat-cash-shortage",
                "beat_level": "major",
                "parent_major_beat_id": None,
                "source_gap_ids": [],
                "scene_functions": ["execution"],
                "character_states": [
                    {
                        "character_id": "c-takase",
                        "goal": "raise cash",
                        "fear": "miss the deadline",
                        "belief": "sales can recover",
                        "blind_spot": "ignores payment timing",
                        "known_information": ["cash is low"],
                        "misunderstanding": "booked sales equal cash",
                        "preferred_choice": "seek financing",
                        "personal_cost": "lose credibility",
                        "rational_basis": "past sales arrived on time",
                    },
                    {
                        "character_id": "c-accountant",
                        "goal": "make the deadline explicit",
                        "fear": "payroll failure",
                        "belief": "cash must drive the decision",
                        "blind_spot": "expects numbers alone to persuade",
                        "known_information": ["cash ends in one month"],
                        "misunderstanding": None,
                        "preferred_choice": "cut costs immediately",
                        "personal_cost": "carry financial blame",
                        "rational_basis": "confirmed cash flow",
                    },
                ],
                "goal": "会社の資金状態を確定する。",
                "conflict": "経営陣は危機の深刻さを共有できていない。",
                "state_before": "資金不足は懸念に留まっている。",
                "turning_action": "経理担当が一か月後の資金枯渇を確定する。",
                "state_after": "一か月以内の資金調達が会社存続の条件になる。",
                "next_cause": "主人公が銀行との融資交渉を開始する。",
                "requirement_ids": [],
                "affected_plot_thread_ids": ["thread-company-survival"],
                "participating_character_ids": ["c-takase", "c-accountant"],
                "new_information": "現在の売上では一か月後に運転資金が尽きる。",
            },
            {
                "beat_id": "beat-ip-collateral-decision",
                "beat_level": "supporting",
                "parent_major_beat_id": "beat-default-risk",
                "source_gap_ids": ["gap-cash-to-default"],
                "scene_functions": ["execution"],
                "character_states": [
                    {
                        "character_id": "c-takase",
                        "goal": "secure the loan",
                        "fear": "lose the company",
                        "belief": "repayment will protect the rights",
                        "blind_spot": "underestimates default",
                        "known_information": ["collateral is required"],
                        "misunderstanding": "success is repeatable",
                        "preferred_choice": "accept collateral",
                        "personal_cost": "lose the work",
                        "rational_basis": "no safer loan remains",
                    },
                    {
                        "character_id": "c-bank-manager",
                        "goal": "secure repayment",
                        "fear": "approve an unsecured risk",
                        "belief": "the rights are recoverable assets",
                        "blind_spot": "ignores their symbolic value",
                        "known_information": ["the loan lacks coverage"],
                        "misunderstanding": None,
                        "preferred_choice": "require collateral",
                        "personal_cost": "own a bad approval",
                        "rational_basis": "bank policy requires security",
                    },
                ],
                "goal": "融資条件を確定し、会社の資金を確保する。",
                "conflict": "会社存続には融資が必要だが、失敗すれば作品の権利を失う。",
                "state_before": "通常融資を受けられる可能性が残っている。",
                "turning_action": "銀行が知財担保を要求し、高瀬が承認する。",
                "state_after": "融資の道は開くが、作品の権利喪失リスクが確定する。",
                "next_cause": "融資金の使途を巡る社内対立が発生する。",
                "requirement_ids": ["req-ip-collateral"],
                "affected_plot_thread_ids": [
                    "thread-company-survival",
                    "thread-ip-ownership",
                ],
                "participating_character_ids": ["c-takase", "c-bank-manager"],
                "decision": "高瀬が知的財産の担保設定を承認する。",
                "irreversible_consequence": "債務不履行時に作品の権利を失い得る。",
            },
            {
                "beat_id": "beat-default-risk",
                "beat_level": "major",
                "parent_major_beat_id": None,
                "source_gap_ids": [],
                "scene_functions": ["execution"],
                "character_states": [
                    {
                        "character_id": "c-takase",
                        "goal": "stop enforcement",
                        "fear": "lose the rights",
                        "belief": "more time can solve it",
                        "blind_spot": "keeps hiding information",
                        "known_information": ["repayment has failed"],
                        "misunderstanding": "the bank can waive terms",
                        "preferred_choice": "request an extension",
                        "personal_cost": "lose authority",
                        "rational_basis": "transfer has not happened yet",
                    },
                    {
                        "character_id": "c-bank-manager",
                        "goal": "enforce the agreement",
                        "fear": "lose recovery rights",
                        "belief": "contract terms are binding",
                        "blind_spot": "ignores creative harm",
                        "known_information": ["default occurred"],
                        "misunderstanding": None,
                        "preferred_choice": "issue notice",
                        "personal_cost": "own a failed recovery",
                        "rational_basis": "the deadline passed",
                    },
                ],
                "goal": "事業失敗後の権利状態を確定する。",
                "conflict": "返済猶予を得られなければ作品の権利を維持できない。",
                "state_before": "担保権の実行は契約上の可能性に留まっている。",
                "turning_action": "銀行が返済期限と担保権実行の手続開始を通知する。",
                "state_after": "作品の権利喪失が目前の現実になる。",
                "next_cause": None,
                "requirement_ids": ["req-ip-collateral"],
                "affected_plot_thread_ids": [
                    "thread-company-survival",
                    "thread-ip-ownership",
                ],
                "participating_character_ids": ["c-takase", "c-bank-manager"],
                "irreversible_consequence": "期限までに返済できなければ担保権が実行される。",
            },
        ],
    }


@pytest.fixture
def story_causal_gaps() -> dict[str, object]:
    return _golden_example("story-causal-gaps.json")


@pytest.fixture
def story_plot() -> dict[str, object]:
    return {
        "plot_id": "plot-main",
        "central_question": "高瀬は作品を守りながら会社を存続させられるか。",
        "initial_state": "会社は資金難だが、危機の深刻さは共有されていない。",
        "final_state": "会社存続の選択により、作品の権利喪失が目前になる。",
        "main_beat_ids": [
            "beat-cash-shortage",
            "beat-ip-collateral-decision",
            "beat-default-risk",
        ],
        "causal_links": [
            {
                "cause_beat_id": "beat-cash-shortage",
                "effect_beat_id": "beat-ip-collateral-decision",
                "relation": "therefore",
                "description": "資金期限が確定したため、高瀬は厳しい融資条件を検討する。",
            },
            {
                "cause_beat_id": "beat-ip-collateral-decision",
                "effect_beat_id": "beat-default-risk",
                "relation": "therefore",
                "description": "担保設定を承認したため、返済失敗が権利喪失へ直結する。",
            },
        ],
        "plot_threads": [
            {
                "thread_id": "thread-company-survival",
                "question": "会社を存続させられるか。",
                "beat_ids": [
                    "beat-cash-shortage",
                    "beat-ip-collateral-decision",
                    "beat-default-risk",
                ],
                "status": "resolved",
                "resolution": "資金は得たが、返済失敗によって存続が再び危機に陥る。",
            },
            {
                "thread_id": "thread-ip-ownership",
                "question": "作品の権利を維持できるか。",
                "beat_ids": [
                    "beat-ip-collateral-decision",
                    "beat-default-risk",
                ],
                "status": "intentionally_unresolved",
                "resolution": None,
            },
        ],
        "climax_beat_id": "beat-default-risk",
        "requirement_coverage": [
            {
                "requirement_id": "req-ip-collateral",
                "satisfied_by_beat_ids": [
                    "beat-ip-collateral-decision",
                    "beat-default-risk",
                ],
                "status": "satisfied",
                "explanation": "担保条件の提示、承認、結果をビートとして描く。",
            },
            {
                "requirement_id": "req-no-rescue",
                "satisfied_by_beat_ids": [],
                "status": "satisfied",
                "explanation": "外部救済を解決手段に使用していない。",
            },
        ],
        "intentionally_unresolved_thread_ids": ["thread-ip-ownership"],
    }


@pytest.fixture
def story_design() -> dict[str, object]:
    return {
        "title": "担保にした物語",
        "plot_id": "plot-main",
        "central_question": "高瀬は作品を守りながら会社を存続させられるか。",
        "initial_state": "会社は資金難だが、危機の深刻さは共有されていない。",
        "final_state": "会社存続の選択により、作品の権利喪失が目前になる。",
        "theme_progression": [
            {
                "stage_id": "theme-stage-protection-cost",
                "statement": "会社を守る選択が作品を危険にさらす。",
                "beat_ids": [
                    "beat-ip-collateral-decision",
                    "beat-default-risk",
                ],
            }
        ],
        "character_arcs": [
            {
                "arc_id": "arc-takase-responsibility",
                "character_id": "c-takase",
                "initial_state": "高瀬は会社と作品の両方を守れると考えている。",
                "turning_beat_ids": [
                    "beat-ip-collateral-decision",
                    "beat-default-risk",
                ],
                "final_state": "高瀬は選択の代償を自分の責任として引き受ける。",
            }
        ],
        "relationship_arcs": [],
        "foreshadowing": [
            {
                "foreshadow_id": "foreshadow-collateral-risk",
                "plant_beat_id": "beat-ip-collateral-decision",
                "payoff_beat_id": "beat-default-risk",
                "description": "契約時に示した権利喪失条件を返済危機で現実化する。",
            }
        ],
        "information_reveals": [
            {
                "reveal_id": "reveal-cash-deadline",
                "information": "運転資金は一か月後に尽きる。",
                "revealed_in_beat_id": "beat-cash-shortage",
                "known_by_character_ids": ["c-takase", "c-accountant"],
            }
        ],
        "continuity_constraints": [
            {
                "constraint_id": "constraint-ip-collateral-active",
                "category": "possession",
                "statement": "担保契約後、返済完了まで作品の権利は制約を受ける。",
                "established_by_beat_id": "beat-ip-collateral-decision",
            }
        ],
        "scene_assembly_requirements": [
            {
                "assembly_requirement_id": "assembly-bank-decision",
                "beat_ids": ["beat-ip-collateral-decision"],
                "instruction": "担保条件の提示と承認を同じ場面内で実際に描く。",
            }
        ],
    }


@pytest.mark.parametrize(
    ("schema_name", "fixture_name"),
    [
        ("story-requirements.schema.json", "story_requirements"),
        ("story-beats.schema.json", "story_beats"),
        ("story-causal-gaps.schema.json", "story_causal_gaps"),
        ("story-plot.schema.json", "story_plot"),
        ("story-design.schema.json", "story_design"),
    ],
)
def test_beat_first_artifact_examples_match_schema(
    request: pytest.FixtureRequest,
    schema_name: str,
    fixture_name: str,
) -> None:
    instance = request.getfixturevalue(fixture_name)

    _validator(schema_name).validate(instance)


def test_story_requirements_rejects_inferred_source(
    story_requirements: dict[str, object],
) -> None:
    invalid = copy.deepcopy(story_requirements)
    invalid["requirements"][0]["source"]["kind"] = "model_inference"  # type: ignore[index]

    errors = list(_validator("story-requirements.schema.json").iter_errors(invalid))

    assert errors


def test_story_beats_rejects_chapter_assignment(
    story_beats: dict[str, object],
) -> None:
    invalid = copy.deepcopy(story_beats)
    invalid["beats"][0]["chapter_no"] = 1  # type: ignore[index]

    errors = list(_validator("story-beats.schema.json").iter_errors(invalid))

    assert errors


def test_story_beats_requires_hierarchy_fields(
    story_beats: dict[str, object],
) -> None:
    invalid = copy.deepcopy(story_beats)
    del invalid["beats"][0]["beat_level"]  # type: ignore[index]

    errors = list(_validator("story-beats.schema.json").iter_errors(invalid))

    assert errors


def test_story_beats_rejects_unknown_beat_level(
    story_beats: dict[str, object],
) -> None:
    invalid = copy.deepcopy(story_beats)
    invalid["beats"][0]["beat_level"] = "minor"  # type: ignore[index]

    errors = list(_validator("story-beats.schema.json").iter_errors(invalid))

    assert errors


def test_story_plot_rejects_unknown_causal_relation(
    story_plot: dict[str, object],
) -> None:
    invalid = copy.deepcopy(story_plot)
    invalid["causal_links"][0]["relation"] = "and_then"  # type: ignore[index]

    errors = list(_validator("story-plot.schema.json").iter_errors(invalid))

    assert errors


def test_story_design_rejects_scene_or_chapter_structure(
    story_design: dict[str, object],
) -> None:
    invalid = copy.deepcopy(story_design)
    invalid["chapters"] = []

    errors = list(_validator("story-design.schema.json").iter_errors(invalid))

    assert errors


def test_story_scene_requires_completed_dynamic_ids() -> None:
    invalid = _golden_example("story-scenes.reviewed.json")
    del invalid["scenes"][0]["interaction_guidance"][
        "completed_dynamic_ids"
    ]

    errors = list(
        _validator("story-scenes.schema.json").iter_errors(invalid)
    )

    assert errors


def test_story_scene_completion_and_intended_change_must_agree() -> None:
    without_completion = _golden_example("story-scenes.reviewed.json")
    active_guidance = next(
        scene["interaction_guidance"]
        for scene in without_completion["scenes"]
        if scene["interaction_guidance"]["completed_dynamic_ids"]
    )
    active_guidance["completed_dynamic_ids"] = []
    assert list(
        _validator("story-scenes.schema.json").iter_errors(
            without_completion
        )
    )

    without_change = _golden_example("story-scenes.reviewed.json")
    active_guidance = next(
        scene["interaction_guidance"]
        for scene in without_change["scenes"]
        if scene["interaction_guidance"]["completed_dynamic_ids"]
    )
    active_guidance["intended_change"] = None
    assert list(
        _validator("story-scenes.schema.json").iter_errors(without_change)
    )


def test_story_scene_allows_only_one_completion_per_intended_change() -> None:
    invalid = _golden_example("story-scenes.reviewed.json")
    guidance = next(
        scene["interaction_guidance"]
        for scene in invalid["scenes"]
        if scene["interaction_guidance"]["completed_dynamic_ids"]
    )
    guidance["completed_dynamic_ids"].append(
        "interaction-dynamic-second-completion"
    )

    assert list(
        _validator("story-scenes.schema.json").iter_errors(invalid)
    )


def test_nonverbal_story_scene_can_set_up_a_later_completion() -> None:
    setup = _golden_example("story-scenes.reviewed.json")
    guidance = next(
        scene["interaction_guidance"]
        for scene in setup["scenes"]
        if scene["interaction_guidance"]["interaction_mode"] == "nonverbal"
    )
    guidance["completed_dynamic_ids"] = []
    guidance["intended_change"] = None

    _validator("story-scenes.schema.json").validate(setup)


@pytest.mark.parametrize(
    ("schema_name", "example_name"),
    [
        ("story-requirements.schema.json", "story-requirements.json"),
        ("story-beats.schema.json", "story-beats.reviewed.json"),
        ("story-plot.schema.json", "story-plot.reviewed.json"),
        ("story-design.schema.json", "story-design.json"),
        (
            "character-interaction-dynamics.schema.json",
            "character-interaction-dynamics.json",
        ),
        ("story-scenes.schema.json", "story-scenes.reviewed.json"),
        ("story-chapters.schema.json", "story-chapters.reviewed.json"),
    ],
)
def test_golden_examples_match_schema(
    schema_name: str,
    example_name: str,
) -> None:
    _validator(schema_name).validate(_golden_example(example_name))


def test_golden_examples_have_consistent_references() -> None:
    requirements = _golden_example("story-requirements.json")
    beats = _golden_example("story-beats.reviewed.json")
    plot = _golden_example("story-plot.reviewed.json")
    design = _golden_example("story-design.json")
    dynamics = _golden_example("character-interaction-dynamics.json")
    character_profiles = _golden_example("character-profiles.json")

    validate_beat_first_artifacts(
        requirements=requirements,
        beats=beats,
        plot=plot,
        design=design,
    )
    assert (
        validate_character_interaction_dynamics(
            dynamics=dynamics,
            beats=beats,
            plot=plot,
            design=design,
            character_profiles=character_profiles,
        )
        == ()
    )
