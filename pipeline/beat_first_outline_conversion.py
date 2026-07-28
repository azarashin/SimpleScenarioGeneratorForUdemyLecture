from __future__ import annotations

from copy import deepcopy
from typing import Any


class BeatFirstOutlineConversionError(ValueError):
    pass


def convert_beat_first_outline(
    *,
    requirements: dict[str, Any],
    beats: dict[str, Any],
    plot: dict[str, Any],
    design: dict[str, Any],
    dynamics: dict[str, Any],
    scenes: dict[str, Any],
    chapters: dict[str, Any],
    target_characters: int = 1200,
) -> tuple[dict[str, Any], dict[str, Any]]:
    """Convert reviewed beat-first artifacts to the legacy prose outline shape."""
    beat_by_id = {item["beat_id"]: item for item in beats["beats"]}
    scene_by_id = {item["scene_id"]: item for item in scenes["scenes"]}
    dynamic_by_id = {
        item["interaction_dynamic_id"]: item
        for item in dynamics["dynamics"]
    }
    ordered_scene_ids = [
        scene_id
        for chapter in chapters["chapters"]
        for scene_id in chapter["included_scene_ids"]
    ]
    event_id_by_realization: dict[tuple[str, str], str] = {}
    first_event_id_by_beat: dict[str, str] = {}
    last_event_id_by_beat: dict[str, str] = {}
    previous_event_id_by_realization: dict[tuple[str, str], str | None] = {}
    scene_number_by_id = {
        scene_id: index for index, scene_id in enumerate(ordered_scene_ids, start=1)
    }
    for scene_id in ordered_scene_ids:
        scene = scene_by_id[scene_id]
        phase = scene_number_by_id[scene_id]
        for beat_index, realization in enumerate(
            scene["beat_realizations"], start=1
        ):
            beat_id = realization["beat_id"]
            event_id = f"phase-{phase}-beat-{beat_index}"
            realization_key = (scene_id, beat_id)
            previous_event_id_by_realization[realization_key] = (
                last_event_id_by_beat.get(beat_id)
            )
            event_id_by_realization[realization_key] = event_id
            first_event_id_by_beat.setdefault(beat_id, event_id)
            last_event_id_by_beat[beat_id] = event_id

    _validate_inputs(
        beat_by_id=beat_by_id,
        scene_by_id=scene_by_id,
        chapters=chapters,
        event_id_by_realization=event_id_by_realization,
    )

    locations: dict[str, dict[str, Any]] = {}
    for scene in scenes["scenes"]:
        setting = scene["setting"]
        locations.setdefault(
            setting["location_id"],
            {
                "location_id": setting["location_id"],
                "name": setting["location_name"],
                "description": f"{setting['location_name']}。時刻指定: {setting['time']}",
                "parent_location_id": None,
            },
        )

    thread_open: dict[str, list[str]] = {}
    thread_resolve: dict[str, list[str]] = {}
    story_threads = []
    for thread in plot["plot_threads"]:
        first_beat = thread["beat_ids"][0]
        last_beat = thread["beat_ids"][-1]
        thread_open.setdefault(first_beat, []).append(thread["thread_id"])
        resolve_event_id = None
        if thread["status"] == "resolved":
            thread_resolve.setdefault(last_beat, []).append(thread["thread_id"])
            resolve_event_id = last_event_id_by_beat[last_beat]
        story_threads.append(
            {
                "thread_id": thread["thread_id"],
                "description": thread["question"],
                "open_event_id": first_event_id_by_beat[first_beat],
                "resolve_event_id": resolve_event_id,
            }
        )

    clue_plant: dict[str, list[str]] = {}
    clue_payoff: dict[str, list[str]] = {}
    for item in design["foreshadowing"]:
        clue_plant.setdefault(item["plant_beat_id"], []).append(
            item["foreshadow_id"]
        )
        clue_payoff.setdefault(item["payoff_beat_id"], []).append(
            item["foreshadow_id"]
        )
    arc_changes: dict[str, list[dict[str, str]]] = {}
    for arc in design["character_arcs"]:
        for beat_id in arc["turning_beat_ids"]:
            arc_changes.setdefault(beat_id, []).append(
                {
                    "character_id": arc["character_id"],
                    "description": (
                        f"{arc['initial_state']}から{arc['final_state']}へ向かう転換"
                    ),
                }
            )
    reveal_by_beat = {
        item["revealed_in_beat_id"]: item["information"]
        for item in design["information_reveals"]
    }
    incoming_causes: dict[str, list[str]] = {}
    for link in plot["causal_links"]:
        incoming_causes.setdefault(link["effect_beat_id"], []).append(
            link["cause_beat_id"]
        )

    appeared: set[str] = set()
    last_location: dict[str, tuple[str, str]] = {}
    converted_chapters = []
    trace_chapters = []
    global_scene_index = 0
    for chapter_no, chapter in enumerate(chapters["chapters"], start=1):
        converted_sections = []
        trace_sections = []
        for section_no, scene_id in enumerate(
            chapter["included_scene_ids"], start=1
        ):
            global_scene_index += 1
            scene = scene_by_id[scene_id]
            events = [
                {
                    "event_id": event_id_by_realization[(scene_id, realization["beat_id"])],
                    "description": (
                        f"{beat_by_id[realization['beat_id']]['turning_action']} "
                        f"({' / '.join(realization['scene_functions'])})"
                    ),
                }
                for realization in scene["beat_realizations"]
            ]
            subsections = []
            for beat_index, realization in enumerate(
                scene["beat_realizations"], start=1
            ):
                beat_id = realization["beat_id"]
                beat = beat_by_id[beat_id]
                event = events[beat_index - 1]
                is_final_realization = (
                    event["event_id"] == last_event_id_by_beat[beat_id]
                )
                known_information = []
                if is_final_realization and beat.get("new_information"):
                    known_information.append(beat["new_information"])
                if is_final_realization and beat_id in reveal_by_beat:
                    known_information.append(reveal_by_beat[beat_id])
                relationship_changes = (
                    [beat["relationship_change"]]
                    if is_final_realization and beat.get("relationship_change")
                    else []
                )
                opened_thread_ids = (
                    thread_open.get(beat_id, [])
                    if event["event_id"] == first_event_id_by_beat[beat_id]
                    else []
                )
                psychological_focus = _psychological_focus_for(
                    scene=scene,
                    beat_id=beat_id,
                    beat_participant_character_ids=beat[
                        "participating_character_ids"
                    ],
                    dynamic_by_id=dynamic_by_id,
                )
                subsections.append(
                    {
                        "subsection_no": beat_index,
                        "subsection_title": (
                            scene["scene_title"]
                            if len(events) == 1
                            else f"{scene['scene_title']} — 転換{beat_index}"
                        ),
                        "subsection_purpose": beat["goal"],
                        "key_events": [event],
                        "start_state": (
                            beat["state_before"]
                            if event["event_id"] == first_event_id_by_beat[beat_id]
                            else scene["state_before"]
                        ),
                        "state_change": event,
                        "end_state": (
                            beat["state_after"]
                            if is_final_realization
                            else scene["state_after"]
                        ),
                        "character_states": [
                            state
                            for state in beat["character_states"]
                            if state["character_id"]
                            in scene["participating_character_ids"]
                        ],
                        "psychological_focus": psychological_focus,
                        "planned_state_updates": {
                            "character_locations": [],
                            "possessions": [],
                            "known_information": known_information,
                            "relationship_changes": relationship_changes,
                            "introduced_entities": [],
                            "opened_thread_ids": opened_thread_ids,
                            "resolved_thread_ids": (
                                thread_resolve.get(beat_id, [])
                                if is_final_realization
                                else []
                            ),
                            "planted_clue_ids": (
                                clue_plant.get(beat_id, [])
                                if event["event_id"]
                                == first_event_id_by_beat[beat_id]
                                else []
                            ),
                            "paid_off_clue_ids": (
                                clue_payoff.get(beat_id, [])
                                if is_final_realization
                                else []
                            ),
                            "character_arc_changes": (
                                arc_changes.get(beat_id, [])
                                if is_final_realization
                                else []
                            ),
                            "resulting_state_summary": (
                                beat["state_after"]
                                if is_final_realization
                                else scene["state_after"]
                            ),
                        },
                        "structural_budget": {
                            "target_characters": target_characters,
                            "beat_count": 1,
                            "scene_count": 1,
                            "dialogue_ratio": (
                                0.0
                                if psychological_focus["expression_channel"]
                                == "nonverbal"
                                else 0.55
                            ),
                            "narration_ratio": (
                                1.0
                                if psychological_focus["expression_channel"]
                                == "nonverbal"
                                else 0.45
                            ),
                            "state_changes_required": 1,
                            "major_decisions_required": int(
                                any(
                                    function in {"choice", "decision"}
                                    for function in realization["scene_functions"]
                                )
                            ),
                            "unresolved_elements_required": len(
                                opened_thread_ids
                            ),
                        },
                        "must_not_repeat": [
                            f"完了済みの開始状態を再説明しない: {beat['state_before']}",
                            f"この転換を次の節へ持ち越さない: {beat['turning_action']}",
                        ],
                    }
                )

            presence = []
            for character_id in scene["participating_character_ids"]:
                first = character_id not in appeared
                prior = last_location.get(character_id)
                same_location = prior and prior[0] == scene["setting"]["location_id"]
                presence.append(
                    {
                        "character_id": character_id,
                        "presence_mode": "in_person",
                        "first_appearance": first,
                        "location_status_before": (
                            "not_introduced" if first else ("known" if prior else "unknown")
                        ),
                        "location_before": prior[1] if prior else None,
                        "location_before_id": prior[0] if prior else None,
                        "entry_explanation": (
                            "物語への初登場として、この場にいる理由を描く"
                            if first
                            else "前の行動結果を受け、この場面の目的に関与する"
                        ),
                        "scene_role": scene["dramatic_function"],
                        "current_activity": scene["scene_goal"],
                        "participation_status": "active",
                        "required_transition_minutes": (
                            0 if first or same_location else 60
                        ),
                    }
                )
                appeared.add(character_id)
                last_location[character_id] = (
                    scene["setting"]["location_id"],
                    scene["setting"]["location_name"],
                )

            causal_links = []
            for realization, event in zip(scene["beat_realizations"], events):
                beat_id = realization["beat_id"]
                beat = beat_by_id[beat_id]
                previous_realization_event = previous_event_id_by_realization[
                    (scene_id, beat_id)
                ]
                causes = (
                    [previous_realization_event]
                    if previous_realization_event is not None
                    else [
                        last_event_id_by_beat[cause]
                        for cause in incoming_causes.get(beat_id, [])
                    ]
                )
                participants = scene["participating_character_ids"]
                actor_ids = participants[:1]
                causal_links.append(
                    {
                        "event_id": event["event_id"],
                        "actor_character_ids": actor_ids,
                        "actor_description": "この状態変化を引き起こす中心人物",
                        "action": beat["turning_action"],
                        "target_character_ids": participants[1:2],
                        "target_description": (
                            "対立または判断の影響を受ける人物"
                            if len(participants) > 1
                            else "現在の物語状況"
                        ),
                        "affected_object": beat["goal"],
                        "causal_origin": (
                            "prior_event" if causes else "background_condition"
                        ),
                        "cause_event_ids": causes,
                        "outcome": beat["state_after"],
                    }
                )

            absolute_start = 9 * 60 + (global_scene_index - 1) * 120
            converted_sections.append(
                {
                    "section_no": section_no,
                    "section_title": scene["scene_title"],
                    "section_purpose": scene["dramatic_function"],
                    "scene_location": scene["setting"]["location_name"],
                    "scene_location_id": scene["setting"]["location_id"],
                    "scene_activity": scene["scene_goal"],
                    "scene_phase": scene["scene_type"],
                    "treatment_type": "scene",
                    "scene_time": {
                        "day": absolute_start // (24 * 60) + 1,
                        "start_time": (
                            f"{absolute_start % (24 * 60) // 60:02d}:"
                            f"{absolute_start % 60:02d}"
                        ),
                        "duration_minutes": 60,
                        "elapsed_since_previous_minutes": (
                            0 if global_scene_index == 1 else 60
                        ),
                        "temporal_relation": "after_previous",
                        "minimum_elapsed_since_previous_minutes": 0,
                        "requires_overnight_gap": False,
                        "duration_basis": (
                            f"原シーン時刻指定「{scene['setting']['time']}」を本文生成時に具体化する"
                        ),
                        "constraint_reason": None,
                    },
                    "key_events": events,
                    "causal_links": causal_links,
                    "participating_characters": scene[
                        "participating_character_ids"
                    ],
                    "participant_presence": presence,
                    "subsections": subsections,
                }
            )
            trace_sections.append(
                {
                    "section_no": section_no,
                    "scene_id": scene_id,
                    "beat_event_mappings": [
                        {
                            "beat_id": realization["beat_id"],
                            "scene_functions": realization["scene_functions"],
                            "event_id": event_id_by_realization[
                                (scene_id, realization["beat_id"])
                            ],
                        }
                        for realization in scene["beat_realizations"]
                    ],
                }
            )
        converted_chapters.append(
            {
                "chapter_no": chapter_no,
                "chapter_title": chapter["chapter_title"],
                "chapter_goal": chapter["chapter_goal"],
                "sections": converted_sections,
            }
        )
        trace_chapters.append(
            {
                "chapter_no": chapter_no,
                "chapter_id": chapter["chapter_id"],
                "sections": trace_sections,
            }
        )

    outline = {
        "title": design["title"],
        "logline": requirements["premise"],
        "story_plan": {
            "initial_state_summary": plot["initial_state"],
            "final_state_goal": plot["final_state"],
            "plot_threads": story_threads,
            "foreshadowing": [
                {
                    "clue_id": item["foreshadow_id"],
                    "description": item["description"],
                    "plant_event_id": first_event_id_by_beat[
                        item["plant_beat_id"]
                    ],
                    "payoff_event_id": last_event_id_by_beat[
                        item["payoff_beat_id"]
                    ],
                }
                for item in design["foreshadowing"]
            ],
            "character_arcs": [
                {
                    "character_id": item["character_id"],
                    "initial_state": item["initial_state"],
                    "turning_event_ids": [
                        last_event_id_by_beat[beat_id]
                        for beat_id in item["turning_beat_ids"]
                    ],
                    "final_state": item["final_state"],
                }
                for item in design["character_arcs"]
            ],
        },
        "location_catalog": list(locations.values()),
        "chapters": converted_chapters,
    }
    traceability = {"plot_id": plot["plot_id"], "chapters": trace_chapters}
    return outline, traceability


def _psychological_focus_for(
    *,
    scene: dict[str, Any],
    beat_id: str,
    beat_participant_character_ids: list[str],
    dynamic_by_id: dict[str, dict[str, Any]],
) -> dict[str, Any]:
    guidance = scene["interaction_guidance"]
    active_dynamics = [
        dynamic_by_id[dynamic_id]
        for dynamic_id in guidance["source_dynamic_ids"]
        if beat_id in dynamic_by_id[dynamic_id]["source_beat_ids"]
    ]
    if guidance["interaction_mode"] == "none" or not active_dynamics:
        return {
            "source_dynamic_ids": [],
            "active_character_ids": [],
            "expression_channel": "none",
            "conversation_onset": None,
            "surface_conflict": None,
            "underlying_conflict": None,
            "protected_self_images": [],
            "active_misreadings": [],
            "unspoken_material": [],
            "intended_change": None,
        }

    local_participant_ids = (
        set(beat_participant_character_ids)
        & set(scene["participating_character_ids"])
    )
    active_character_ids = list(
        dict.fromkeys(
            character_id
            for dynamic in active_dynamics
            for character_id in dynamic["participant_character_ids"]
            if character_id in local_participant_ids
        )
    )
    psychologies = [
        psychology
        for dynamic in active_dynamics
        for psychology in dynamic["participant_psychologies"]
        if psychology["character_id"] in active_character_ids
    ]
    expression_channel = {
        "negotiation": "mixed",
        "emotional_exchange": "mixed",
        "practical_exchange": "dialogue",
        "nonverbal": "nonverbal",
    }[guidance["interaction_mode"]]
    scene_beat_ids = [
        realization["beat_id"] for realization in scene["beat_realizations"]
    ]
    active_source_beats = {
        source_beat_id
        for dynamic in active_dynamics
        for source_beat_id in dynamic["source_beat_ids"]
    }
    completed_dynamic_ids = _completed_dynamic_ids_for_beat(
        scene=scene,
        beat_id=beat_id,
        dynamic_by_id=dynamic_by_id,
    )
    onset_beat_id = next(
        (
            scene_beat_id
            for scene_beat_id in scene_beat_ids
            if scene_beat_id in active_source_beats
        ),
        None,
    )
    unspoken_owner = (
        active_character_ids[0] if active_character_ids else None
    )
    return {
        "source_dynamic_ids": [
            dynamic["interaction_dynamic_id"] for dynamic in active_dynamics
        ],
        "active_character_ids": active_character_ids,
        "expression_channel": expression_channel,
        "conversation_onset": (
            deepcopy(guidance["conversation_onset"])
            if beat_id == onset_beat_id
            else None
        ),
        "surface_conflict": scene["conflict"],
        "underlying_conflict": " / ".join(
            dynamic["dramatic_pressure"] for dynamic in active_dynamics
        ),
        "protected_self_images": [
            {
                "character_id": psychology["character_id"],
                "statement": psychology["self_image_to_protect"],
            }
            for psychology in psychologies
        ],
        "active_misreadings": [
            {
                "character_id": psychology["character_id"],
                "statement": misreading["interpretation"],
            }
            for psychology in psychologies
            for misreading in psychology["possible_misreadings"]
        ],
        "unspoken_material": [
            {
                "character_id": unspoken_owner,
                "statement": statement,
            }
            for statement in guidance["exposure_boundary"][
                "must_remain_unspoken"
            ]
            if unspoken_owner is not None
        ],
        "intended_change": (
            deepcopy(guidance["intended_change"])
            if completed_dynamic_ids
            and guidance["intended_change"] is not None
            else None
        ),
    }


def _completed_dynamic_ids_for_beat(
    *,
    scene: dict[str, Any],
    beat_id: str,
    dynamic_by_id: dict[str, dict[str, Any]],
) -> list[str]:
    """Return dynamics whose scene-level completion belongs to this beat."""
    guidance = scene["interaction_guidance"]
    completed_dynamic_ids = set(guidance["completed_dynamic_ids"])
    scene_beat_ids = [
        realization["beat_id"] for realization in scene["beat_realizations"]
    ]
    result = []
    for dynamic_id in guidance["source_dynamic_ids"]:
        if dynamic_id not in completed_dynamic_ids:
            continue
        dynamic = dynamic_by_id[dynamic_id]
        final_source_beat_id = dynamic["source_beat_ids"][-1]
        if (
            final_source_beat_id in scene_beat_ids
            and beat_id == final_source_beat_id
        ):
            result.append(dynamic_id)
    return result


def _validate_inputs(
    *,
    beat_by_id: dict[str, Any],
    scene_by_id: dict[str, Any],
    chapters: dict[str, Any],
    event_id_by_realization: dict[tuple[str, str], str],
) -> None:
    referenced_scenes = [
        scene_id
        for chapter in chapters["chapters"]
        for scene_id in chapter["included_scene_ids"]
    ]
    if len(referenced_scenes) != len(set(referenced_scenes)):
        raise BeatFirstOutlineConversionError(
            "A reviewed scene cannot be converted more than once"
        )
    if set(referenced_scenes) != set(scene_by_id):
        raise BeatFirstOutlineConversionError(
            "Reviewed chapters must cover every reviewed scene exactly once"
        )
    realized_beat_ids = {
        beat_id for _scene_id, beat_id in event_id_by_realization
    }
    if realized_beat_ids != set(beat_by_id):
        raise BeatFirstOutlineConversionError(
            "Reviewed scenes must cover every reviewed beat at least once"
        )
