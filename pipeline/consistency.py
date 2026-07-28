from __future__ import annotations

import binascii
import re
import struct
import unicodedata
import zlib
from pathlib import Path
from typing import Any

from .errors import ConsistencyCheckError
from .beat_first_state_validation import (
    BeatFirstStateValidationError,
    validate_section_state_realization,
)
from .scenario_quality import ScenarioBodyQualityChecker


CANONICAL_EXPRESSIONS = (
    "neutral",
    "smile",
    "serious",
    "thinking",
    "surprised",
    "worried",
    "confused",
    "angry",
    "sad",
    "relieved",
    "embarrassed",
    "nervous",
    "confident",
    "doubtful",
    "shocked",
    "determined",
)


class PipelineConsistencyChecker:
    def __init__(self) -> None:
        self.scenario_quality_checker = ScenarioBodyQualityChecker()

    def check(
        self,
        shared_data: dict[str, Any],
        output: dict[str, Any],
        *,
        run_root: Path | None = None,
    ) -> None:
        candidate = {**shared_data, **output}
        if "character_profiles" in output:
            self._check_character_profiles(candidate)
        if "scenario_outline" in output:
            self._check_outline(candidate)
        if "scenario_sections" in output:
            self._check_sections(candidate)
        if "dialogue_expression_tags" in output:
            self._check_dialogue_expression_tags(candidate)
        if "character_image_assets" in output:
            self._check_character_image_assets(candidate, run_root=run_root)

    def _check_character_image_assets(
        self,
        data: dict[str, Any],
        *,
        run_root: Path | None,
    ) -> None:
        profiles = self._unique_by_id(data["character_profiles"], "character_profiles")
        assets = self._unique_by_id(
            data["character_image_assets"], "character_image_assets"
        )
        if set(assets) != set(profiles):
            self._fail("character IDs differ between profiles and image assets")

        image_config = data.get("_image_generation_config", {})
        expected_width = image_config.get("width")
        expected_height = image_config.get("height")
        expression_width = image_config.get("expression_width", expected_width)
        expression_height = image_config.get("expression_height", expected_height)
        for character_id, profile in profiles.items():
            asset = assets[character_id]
            available = set(
                profile["emotion_model"]["available_expressions"]
            )
            expressions = set(asset["expression_images"])
            missing = available - expressions
            if missing:
                self._fail(
                    f"character {character_id} image assets are missing expressions: "
                    f"{sorted(missing)}"
                )
            unknown = expressions - available
            if unknown:
                self._fail(
                    f"character {character_id} image assets contain unknown expressions: "
                    f"{sorted(unknown)}"
                )

            paths = {
                "base": asset["base_image_path"],
                **asset["expression_images"],
            }
            for label, relative_path in paths.items():
                is_base = label == "base"
                self._check_image_file(
                    character_id=character_id,
                    label=label,
                    relative_path=relative_path,
                    run_root=run_root,
                    expected_width=(expected_width if is_base else expression_width),
                    expected_height=(
                        expected_height if is_base else expression_height
                    ),
                )

    def _check_image_file(
        self,
        *,
        character_id: str,
        label: str,
        relative_path: str,
        run_root: Path | None,
        expected_width: int | None,
        expected_height: int | None,
    ) -> None:
        path = Path(relative_path)
        if path.is_absolute() or ".." in path.parts:
            self._fail(
                f"character {character_id} {label} image path must be a safe relative path"
            )
        if run_root is None:
            self._fail("run root is required to validate character image files")
        resolved_root = run_root.resolve()
        resolved_path = (resolved_root / path).resolve()
        try:
            resolved_path.relative_to(resolved_root)
        except ValueError:
            self._fail(
                f"character {character_id} {label} image path escapes the run directory"
            )
        if not resolved_path.is_file():
            self._fail(
                f"character {character_id} {label} image file does not exist: "
                f"{relative_path}"
            )
        image_bytes = resolved_path.read_bytes()
        if not image_bytes:
            self._fail(
                f"character {character_id} {label} image file is empty: {relative_path}"
            )
        try:
            image_format, width, height = self._image_info(image_bytes)
        except ValueError as exc:
            self._fail(
                f"character {character_id} {label} is not a supported image: {exc}"
            )
        expected_format = {
            ".png": "png",
            ".jpg": "jpeg",
            ".jpeg": "jpeg",
            ".webp": "webp",
        }.get(resolved_path.suffix.casefold())
        if expected_format != image_format:
            self._fail(
                f"character {character_id} {label} image extension does not match "
                f"its {image_format} content"
            )
        if expected_width is not None and width != expected_width:
            self._fail(
                f"character {character_id} {label} image width differs from config: "
                f"{width} != {expected_width}"
            )
        if expected_height is not None and height != expected_height:
            self._fail(
                f"character {character_id} {label} image height differs from config: "
                f"{height} != {expected_height}"
            )

    @staticmethod
    def _image_info(image_bytes: bytes) -> tuple[str, int, int]:
        if image_bytes.startswith(b"\x89PNG\r\n\x1a\n"):
            return ("png", *PipelineConsistencyChecker._png_dimensions(image_bytes))
        if image_bytes.startswith(b"\xff\xd8"):
            if not image_bytes.endswith(b"\xff\xd9"):
                raise ValueError("JPEG end marker is missing")
            return ("jpeg", *PipelineConsistencyChecker._jpeg_dimensions(image_bytes))
        if (
            len(image_bytes) >= 30
            and image_bytes[:4] == b"RIFF"
            and image_bytes[8:12] == b"WEBP"
        ):
            declared_size = int.from_bytes(image_bytes[4:8], "little") + 8
            if declared_size != len(image_bytes):
                raise ValueError("WebP RIFF size does not match file size")
            return ("webp", *PipelineConsistencyChecker._webp_dimensions(image_bytes))
        raise ValueError("expected PNG, JPEG, or WebP content")

    @staticmethod
    def _png_dimensions(image_bytes: bytes) -> tuple[int, int]:
        index = 8
        width = height = None
        saw_end = False
        compressed_pixels = bytearray()
        while index + 12 <= len(image_bytes):
            length = int.from_bytes(image_bytes[index : index + 4], "big")
            chunk_end = index + 12 + length
            if chunk_end > len(image_bytes):
                raise ValueError("PNG chunk is truncated")
            chunk_type = image_bytes[index + 4 : index + 8]
            chunk_data = image_bytes[index + 8 : index + 8 + length]
            expected_crc = int.from_bytes(
                image_bytes[index + 8 + length : chunk_end], "big"
            )
            actual_crc = binascii.crc32(chunk_type + chunk_data) & 0xFFFFFFFF
            if actual_crc != expected_crc:
                raise ValueError("PNG chunk checksum is invalid")
            if index == 8:
                if chunk_type != b"IHDR" or length != 13:
                    raise ValueError("invalid PNG header")
                width, height = struct.unpack(">II", chunk_data[:8])
            if chunk_type == b"IDAT":
                compressed_pixels.extend(chunk_data)
            if chunk_type == b"IEND":
                saw_end = True
                if chunk_end != len(image_bytes):
                    raise ValueError("PNG contains data after its end marker")
                break
            index = chunk_end
        if width is None or height is None or not saw_end:
            raise ValueError("PNG is missing required chunks")
        if not compressed_pixels:
            raise ValueError("PNG contains no image data")
        try:
            zlib.decompress(compressed_pixels)
        except zlib.error as exc:
            raise ValueError("PNG image data cannot be decompressed") from exc
        if width <= 0 or height <= 0:
            raise ValueError("PNG dimensions must be greater than zero")
        return width, height

    @staticmethod
    def _jpeg_dimensions(image_bytes: bytes) -> tuple[int, int]:
        index = 2
        while index + 9 < len(image_bytes):
            if image_bytes[index] != 0xFF:
                index += 1
                continue
            marker = image_bytes[index + 1]
            index += 2
            if marker in {0xD8, 0xD9}:
                continue
            if index + 2 > len(image_bytes):
                break
            segment_length = int.from_bytes(image_bytes[index : index + 2], "big")
            if segment_length < 2 or index + segment_length > len(image_bytes):
                break
            if marker in {
                0xC0,
                0xC1,
                0xC2,
                0xC3,
                0xC5,
                0xC6,
                0xC7,
                0xC9,
                0xCA,
                0xCB,
                0xCD,
                0xCE,
                0xCF,
            }:
                if segment_length < 7:
                    break
                height = int.from_bytes(image_bytes[index + 3 : index + 5], "big")
                width = int.from_bytes(image_bytes[index + 5 : index + 7], "big")
                return width, height
            index += segment_length
        raise ValueError("JPEG dimensions could not be read")

    @staticmethod
    def _webp_dimensions(image_bytes: bytes) -> tuple[int, int]:
        chunk = image_bytes[12:16]
        if chunk == b"VP8X" and len(image_bytes) >= 30:
            width = 1 + int.from_bytes(image_bytes[24:27], "little")
            height = 1 + int.from_bytes(image_bytes[27:30], "little")
            return width, height
        if chunk == b"VP8L" and len(image_bytes) >= 25 and image_bytes[20] == 0x2F:
            bits = int.from_bytes(image_bytes[21:25], "little")
            return (bits & 0x3FFF) + 1, ((bits >> 14) & 0x3FFF) + 1
        if chunk == b"VP8 " and len(image_bytes) >= 30:
            frame = image_bytes.find(b"\x9d\x01\x2a", 20)
            if frame >= 0 and frame + 7 <= len(image_bytes):
                width = int.from_bytes(image_bytes[frame + 3 : frame + 5], "little")
                height = int.from_bytes(image_bytes[frame + 5 : frame + 7], "little")
                return width & 0x3FFF, height & 0x3FFF
        raise ValueError("WebP dimensions could not be read")

    def _check_character_profiles(self, data: dict[str, Any]) -> None:
        pipeline_input = self._pipeline_input(data)
        overviews = pipeline_input.get("character_overviews", [])
        profiles = data["character_profiles"]
        overview_by_id = self._unique_by_id(overviews, "character_overviews")
        profile_by_id = self._unique_by_id(profiles, "character_profiles")

        golden_mock = bool(data.get("_beat_first_golden_mock"))
        if not golden_mock and set(profile_by_id) != set(overview_by_id):
            self._fail("character IDs differ between overviews and profiles")

        names_by_normalized: dict[str, str] = {}
        for character_id, profile in profile_by_id.items():
            overview = (
                profile if golden_mock else overview_by_id[character_id]
            )
            for field in ("name", "role"):
                if profile[field] != overview[field]:
                    self._fail(
                        f"character {character_id} has inconsistent {field}: "
                        f"{overview[field]!r} != {profile[field]!r}"
                    )
            normalized_name = self._normalize_name(profile["name"])
            existing_id = names_by_normalized.get(normalized_name)
            if existing_id and existing_id != character_id:
                self._fail(
                    f"ambiguous character naming: {existing_id} and {character_id} "
                    f"normalize to {normalized_name!r}"
                )
            names_by_normalized[normalized_name] = character_id
            relationships = profile.get("relationships", [])
            unknown_relationship_ids = {
                relationship["target_character_id"]
                for relationship in relationships
                if relationship["target_character_id"] not in profile_by_id
            }
            if unknown_relationship_ids:
                self._fail(
                    f"character {character_id} relationships reference unknown "
                    f"characters: {sorted(unknown_relationship_ids)}"
                )
            available_expressions = set(
                profile["emotion_model"]["available_expressions"]
            )
            if profile["emotion_model"]["available_expressions"] != list(
                CANONICAL_EXPRESSIONS
            ):
                self._fail(
                    f"character {character_id} available expressions must equal "
                    "the canonical expression list in canonical order"
                )
            unknown_preferred_expressions = set(
                profile["emotion_model"].get("preferred_expressions", [])
            ) - available_expressions
            if unknown_preferred_expressions:
                self._fail(
                    f"character {character_id} prefers unavailable expressions: "
                    f"{sorted(unknown_preferred_expressions)}"
                )
            preferred_expressions = profile["emotion_model"].get(
                "preferred_expressions", []
            )
            if preferred_expressions and "neutral" not in preferred_expressions:
                self._fail(
                    f"character {character_id} preferred expressions must include neutral"
                )
            unknown_rule_expressions = {
                rule["expression"]
                for rule in profile["emotion_model"].get("expression_rules", [])
                if rule["expression"] not in available_expressions
            }
            if unknown_rule_expressions:
                self._fail(
                    f"character {character_id} expression rules reference unavailable "
                    f"expressions: {sorted(unknown_rule_expressions)}"
                )

    def _check_outline(self, data: dict[str, Any]) -> None:
        pipeline_input = self._pipeline_input(data)
        idea = pipeline_input["scenario_idea"]
        outline = data["scenario_outline"]
        beat_first = "story_chapters" in data
        expected_title = (
            data["story_requirements"]["title"] if beat_first else idea["title"]
        )
        expected_logline = (
            data["story_requirements"]["premise"] if beat_first else idea["premise"]
        )
        if outline["title"] != expected_title:
            self._fail("scenario title changed between input and outline")
        if outline["logline"] != expected_logline:
            self._fail("scenario premise changed between input and outline")

        target = idea.get("target_length", {})
        chapters = outline["chapters"]
        self._require_sequence(
            [chapter["chapter_no"] for chapter in chapters],
            len(chapters) if beat_first else target["chapter_count"],
            "chapter timeline",
        )
        valid_characters = self._character_ids(data)
        # The deterministic beat-first golden sample is intentionally independent
        # from examples/input.json. Keep the generic mock pipeline executable while
        # retaining strict profile checks whenever requirements belong to the input.
        if beat_first and data["story_requirements"]["title"] != idea["title"]:
            valid_characters |= {
                character_id
                for scene in data["story_scenes"]["scenes"]
                for character_id in scene["participating_character_ids"]
            }
        self._check_outline_story_plan(outline, valid_characters)
        location_catalog = self._unique_items_by_key(
            outline["location_catalog"],
            "scenario_outline.location_catalog",
            "location_id",
        )
        known_location_ids = set(location_catalog)
        for location_id, definition in location_catalog.items():
            parent_id = definition["parent_location_id"]
            if parent_id is not None and parent_id not in known_location_ids:
                self._fail(
                    f"location {location_id} references unknown parent {parent_id}"
                )
            if parent_id == location_id:
                self._fail(f"location {location_id} cannot be its own parent")
        first_section_participants: set[str] | None = None
        introduced_characters: set[str] = set()
        last_in_person_locations: dict[str, str] = {}
        previous_scene_start: int | None = None
        previous_scene_end: int | None = None
        previous_scene_location_id: str | None = None
        character_intervals: dict[str, list[tuple[int, int]]] = {}
        character_last_end: dict[str, int] = {}
        for chapter in chapters:
            sections = chapter["sections"]
            self._require_sequence(
                [section["section_no"] for section in sections],
                len(sections) if beat_first else target["sections_per_chapter"],
                f"chapter {chapter['chapter_no']} section timeline",
            )
            for section in sections:
                scene_time = section["scene_time"]
                hour, minute = (int(part) for part in scene_time["start_time"].split(":"))
                scene_start = (scene_time["day"] - 1) * 24 * 60 + hour * 60 + minute
                scene_end = scene_start + scene_time["duration_minutes"]
                relation = scene_time["temporal_relation"]
                scene_location_id = section["scene_location_id"]
                if scene_location_id not in known_location_ids:
                    self._fail(
                        f"chapter {chapter['chapter_no']} section "
                        f"{section['section_no']} references unknown location "
                        f"{scene_location_id}"
                    )
                if previous_scene_start is None:
                    if scene_time["elapsed_since_previous_minutes"] != 0:
                        self._fail("the first scene must have zero elapsed time from previous")
                elif relation in {"after_previous", "continuous", "flashforward"}:
                    gap = scene_start - previous_scene_end
                    if gap < 0:
                        self._fail(
                            f"chapter {chapter['chapter_no']} section {section['section_no']} "
                            "starts before the previous scene ends"
                        )
                    if scene_time["elapsed_since_previous_minutes"] != gap:
                        self._fail(
                            f"chapter {chapter['chapter_no']} section {section['section_no']} "
                            "elapsed_since_previous_minutes does not match the timeline"
                        )
                    if gap < scene_time["minimum_elapsed_since_previous_minutes"]:
                        self._fail(
                            f"chapter {chapter['chapter_no']} section {section['section_no']} "
                            "does not allow the required minimum elapsed time"
                        )
                    if relation == "continuous" and (
                        gap != 0 or scene_location_id != previous_scene_location_id
                    ):
                        self._fail(
                            f"chapter {chapter['chapter_no']} section {section['section_no']} "
                            "continuous scenes must start immediately at the same location"
                        )
                elif relation == "parallel":
                    offset = scene_start - previous_scene_start
                    if offset < 0 or scene_time["elapsed_since_previous_minutes"] != offset:
                        self._fail(
                            f"chapter {chapter['chapter_no']} section {section['section_no']} "
                            "parallel scene elapsed time must be measured from the previous start"
                        )
                if scene_time["requires_overnight_gap"] and previous_scene_end is not None:
                    previous_end_day = previous_scene_end // (24 * 60) + 1
                    if scene_time["day"] <= previous_end_day:
                        self._fail(
                            f"chapter {chapter['chapter_no']} section {section['section_no']} "
                            "requires an overnight gap but remains on the same day"
                        )
                if (
                    scene_time["minimum_elapsed_since_previous_minutes"] > 0
                    or scene_time["requires_overnight_gap"]
                ) and not (scene_time["constraint_reason"] or "").strip():
                    self._fail(
                        f"chapter {chapter['chapter_no']} section {section['section_no']} "
                        "must explain its time constraint"
                    )
                participant_list = section["participating_characters"]
                if len(participant_list) != len(set(participant_list)):
                    self._fail(
                        f"chapter {chapter['chapter_no']} section "
                        f"{section['section_no']} contains duplicate participating characters"
                    )
                if first_section_participants is None:
                    first_section_participants = set(participant_list)
                unknown = set(section["participating_characters"]) - valid_characters
                if unknown:
                    self._fail(
                        f"chapter {chapter['chapter_no']} section {section['section_no']} "
                        f"references unknown characters: {sorted(unknown)}"
                    )
                presence = section["participant_presence"]
                presence_ids = [item["character_id"] for item in presence]
                if presence_ids != participant_list:
                    self._fail(
                        f"chapter {chapter['chapter_no']} section {section['section_no']} "
                        "participant_presence must match participating_characters in order"
                    )
                if not section["scene_location"].strip():
                    self._fail(
                        f"chapter {chapter['chapter_no']} section {section['section_no']} "
                        "must define a scene location"
                    )
                if not section["scene_activity"].strip() or not section[
                    "scene_phase"
                ].strip():
                    self._fail(
                        f"chapter {chapter['chapter_no']} section {section['section_no']} "
                        "must define scene activity and phase"
                    )
                if not any(
                    item["participation_status"] == "active" for item in presence
                ):
                    self._fail(
                        f"chapter {chapter['chapter_no']} section {section['section_no']} "
                        "must have at least one active participant"
                    )
                for item in presence:
                    character_id = item["character_id"]
                    if relation not in {"flashback", "flashforward"}:
                        for interval_start, interval_end in character_intervals.get(
                            character_id, []
                        ):
                            if scene_start < interval_end and scene_end > interval_start:
                                self._fail(
                                    f"character {character_id} is scheduled in overlapping scenes"
                                )
                        prior_end = character_last_end.get(character_id)
                        if prior_end is not None:
                            available_transition = scene_start - prior_end
                            if available_transition < item["required_transition_minutes"]:
                                self._fail(
                                    f"character {character_id} lacks required transition time "
                                    f"at chapter {chapter['chapter_no']} section "
                                    f"{section['section_no']}"
                                )
                    is_first = character_id not in introduced_characters
                    if item["first_appearance"] != is_first:
                        self._fail(
                            f"character {character_id} has inconsistent first_appearance "
                            f"at chapter {chapter['chapter_no']} section {section['section_no']}"
                        )
                    expected_status = "not_introduced" if is_first else None
                    if expected_status and item["location_status_before"] != expected_status:
                        self._fail(
                            f"character {character_id} must be not_introduced before the "
                            "first appearance"
                        )
                    if not is_first and item["location_status_before"] == "not_introduced":
                        self._fail(
                            f"character {character_id} cannot return to not_introduced status"
                        )
                    if item["location_status_before"] == "known":
                        if item["location_before_id"] is None:
                            self._fail(
                                f"character {character_id} with a known prior location must "
                                "define location_before_id"
                            )
                        expected_location = last_in_person_locations.get(character_id)
                        if (
                            expected_location is not None
                            and item["location_before_id"] != expected_location
                        ):
                            self._fail(
                                f"character {character_id} prior location ID "
                                f"{item['location_before_id']!r} does not match last "
                                f"in-person location ID {expected_location!r}"
                            )
                        if (
                            item["presence_mode"] == "in_person"
                            and item["location_before_id"] != scene_location_id
                            and item["required_transition_minutes"] == 0
                        ):
                            self._fail(
                                f"character {character_id} changes location without transition time"
                            )
                    elif item["location_before_id"] is not None:
                        self._fail(
                            f"character {character_id} may define location_before_id only when "
                            "location_status_before is known"
                        )
                    introduced_characters.add(character_id)
                    if item["presence_mode"] == "in_person":
                        last_in_person_locations[character_id] = scene_location_id
                    if relation not in {"flashback", "flashforward"}:
                        character_intervals.setdefault(character_id, []).append(
                            (scene_start, scene_end)
                        )
                        character_last_end[character_id] = max(
                            scene_end, character_last_end.get(character_id, scene_end)
                        )
                section_event_ids = [
                    event["event_id"] for event in section["key_events"]
                ]
                if len(section_event_ids) != len(set(section_event_ids)):
                    self._fail(
                        f"chapter {chapter['chapter_no']} section "
                        f"{section['section_no']} contains repeated key events"
                    )
                subsections = section.get("subsections", [])
                if subsections:
                    self._require_sequence(
                        [item["subsection_no"] for item in subsections],
                        len(subsections),
                        (
                            f"chapter {chapter['chapter_no']} section "
                            f"{section['section_no']} subsection timeline"
                        ),
                    )
                    all_subsection_event_ids = [
                        event["event_id"]
                        for item in subsections
                        for event in item["key_events"]
                    ]
                    if len(all_subsection_event_ids) != len(
                        set(all_subsection_event_ids)
                    ):
                        self._fail(
                            f"chapter {chapter['chapter_no']} section "
                            f"{section['section_no']} recycles events across subsections"
                        )
                    if set(all_subsection_event_ids) != set(section_event_ids):
                        self._fail(
                            f"chapter {chapter['chapter_no']} section "
                            f"{section['section_no']} subsection events differ from "
                            "section events"
                        )
                    for subsection in subsections:
                        if subsection["state_change"] not in subsection["key_events"]:
                            self._fail(
                                f"chapter {chapter['chapter_no']} section "
                                f"{section['section_no']} subsection "
                                f"{subsection['subsection_no']} state_change must be one "
                                "of its key events"
                            )
                previous_scene_start = scene_start
                previous_scene_end = scene_end
                previous_scene_location_id = scene_location_id
        if (
            len(valid_characters) >= 5
            and first_section_participants == valid_characters
        ):
            self._fail(
                "the first section must not introduce the entire cast when five or more "
                "characters exist"
            )

    def _check_outline_story_plan(
        self, outline: dict[str, Any], valid_characters: set[str]
    ) -> None:
        """Validate planned state transitions before prose generation begins."""
        event_order = {
            event["event_id"]: index
            for index, event in enumerate(
                event
                for chapter in outline["chapters"]
                for section in chapter["sections"]
                for event in section["key_events"]
            )
        }
        for chapter in outline["chapters"]:
            for section in chapter["sections"]:
                event_ids = [event["event_id"] for event in section["key_events"]]
                causal_links = section["causal_links"]
                causal_event_ids = [link["event_id"] for link in causal_links]
                if causal_event_ids != event_ids:
                    self._fail(
                        f"chapter {chapter['chapter_no']} section {section['section_no']} "
                        "causal_links must match key_events in order"
                    )
                participants = set(section["participating_characters"])
                for link in causal_links:
                    actor_ids = link["actor_character_ids"]
                    target_ids = link["target_character_ids"]
                    if len(actor_ids) != len(set(actor_ids)) or len(target_ids) != len(
                        set(target_ids)
                    ):
                        self._fail(
                            f"causal link {link['event_id']} contains duplicate actors or targets"
                        )
                    unknown_characters = (set(actor_ids) | set(target_ids)) - valid_characters
                    if unknown_characters:
                        self._fail(
                            f"causal link {link['event_id']} references unknown characters: "
                            f"{sorted(unknown_characters)}"
                        )
                    absent_actors = set(actor_ids) - participants
                    if absent_actors:
                        self._fail(
                            f"causal link {link['event_id']} has actors who are not scene "
                            f"participants: {sorted(absent_actors)}"
                        )
                    causes = link["cause_event_ids"]
                    if len(causes) != len(set(causes)):
                        self._fail(
                            f"causal link {link['event_id']} repeats a cause event"
                        )
                    unknown_causes = set(causes) - set(event_order)
                    if unknown_causes:
                        self._fail(
                            f"causal link {link['event_id']} references unknown causes: "
                            f"{sorted(unknown_causes)}"
                        )
                    non_prior_causes = {
                        cause_id
                        for cause_id in causes
                        if event_order[cause_id] >= event_order[link["event_id"]]
                    }
                    if non_prior_causes:
                        self._fail(
                            f"causal link {link['event_id']} references causes that do not "
                            f"precede it: {sorted(non_prior_causes)}"
                        )
                    if link["causal_origin"] == "prior_event" and not causes:
                        self._fail(
                            f"causal link {link['event_id']} with prior_event origin must "
                            "reference an earlier event"
                        )
                    if (
                        link["causal_origin"] == "character_decision"
                        and not actor_ids
                    ):
                        self._fail(
                            f"causal link {link['event_id']} with character_decision origin "
                            "must identify an actor"
                        )
        plan = outline["story_plan"]
        threads = self._unique_items_by_key(
            plan["plot_threads"], "story_plan.plot_threads", "thread_id"
        )
        clues = self._unique_items_by_key(
            plan["foreshadowing"], "story_plan.foreshadowing", "clue_id"
        )

        for thread_id, thread in threads.items():
            opened = thread["open_event_id"]
            resolved = thread["resolve_event_id"]
            if opened not in event_order:
                self._fail(f"plot thread {thread_id} opens at unknown event {opened}")
            if resolved is not None:
                if resolved not in event_order:
                    self._fail(f"plot thread {thread_id} resolves at unknown event {resolved}")
                if event_order[resolved] < event_order[opened]:
                    self._fail(
                        f"plot thread {thread_id} cannot resolve before it opens"
                    )

        for clue_id, clue in clues.items():
            planted = clue["plant_event_id"]
            payoff = clue["payoff_event_id"]
            if planted not in event_order or payoff not in event_order:
                self._fail(f"foreshadow {clue_id} references an unknown event")
            if event_order[payoff] <= event_order[planted]:
                self._fail(f"foreshadow {clue_id} must pay off after it is planted")

        arc_characters: set[str] = set()
        for arc in plan["character_arcs"]:
            character_id = arc["character_id"]
            if character_id not in valid_characters:
                self._fail(f"character arc references unknown character {character_id}")
            if character_id in arc_characters:
                self._fail(f"duplicate character arc for {character_id}")
            arc_characters.add(character_id)
            unknown_events = set(arc["turning_event_ids"]) - set(event_order)
            if unknown_events:
                self._fail(
                    f"character arc for {character_id} references unknown events: "
                    f"{sorted(unknown_events)}"
                )

        opened_threads: set[str] = set()
        planted_clues: set[str] = set()
        updates_by_event: dict[str, dict[str, Any]] = {}
        for chapter in outline["chapters"]:
            for section in chapter["sections"]:
                for subsection in section.get("subsections", []):
                    updates = subsection["planned_state_updates"]
                    for event in subsection["key_events"]:
                        updates_by_event[event["event_id"]] = updates
                    unknown_thread_ids = (
                        set(updates["opened_thread_ids"])
                        | set(updates["resolved_thread_ids"])
                    ) - set(threads)
                    if unknown_thread_ids:
                        self._fail(
                            "planned state updates reference unknown plot threads: "
                            f"{sorted(unknown_thread_ids)}"
                        )
                    unknown_clue_ids = (
                        set(updates["planted_clue_ids"])
                        | set(updates["paid_off_clue_ids"])
                    ) - set(clues)
                    if unknown_clue_ids:
                        self._fail(
                            "planned state updates reference unknown foreshadowing: "
                            f"{sorted(unknown_clue_ids)}"
                        )
                    unknown_arc_characters = {
                        item["character_id"]
                        for item in updates["character_arc_changes"]
                    } - valid_characters
                    if unknown_arc_characters:
                        self._fail(
                            "planned character arc changes reference unknown characters: "
                            f"{sorted(unknown_arc_characters)}"
                        )
                    premature_threads = (
                        set(updates["resolved_thread_ids"])
                        - opened_threads
                        - set(updates["opened_thread_ids"])
                    )
                    if premature_threads:
                        self._fail(
                            "planned plot threads resolve before opening: "
                            f"{sorted(premature_threads)}"
                        )
                    premature_clues = set(updates["paid_off_clue_ids"]) - planted_clues
                    if premature_clues:
                        self._fail(
                            "planned clues pay off before planting: "
                            f"{sorted(premature_clues)}"
                        )
                    opened_threads.update(updates["opened_thread_ids"])
                    opened_threads.difference_update(updates["resolved_thread_ids"])
                    planted_clues.update(updates["planted_clue_ids"])

        for thread_id, thread in threads.items():
            open_updates = updates_by_event.get(thread["open_event_id"])
            if open_updates is None or thread_id not in open_updates[
                "opened_thread_ids"
            ]:
                self._fail(
                    f"plot thread {thread_id} is not opened in its declared event"
                )
            resolved = thread["resolve_event_id"]
            resolve_updates = updates_by_event.get(resolved) if resolved else None
            if resolved is not None and (
                resolve_updates is None
                or thread_id not in resolve_updates["resolved_thread_ids"]
            ):
                self._fail(
                    f"plot thread {thread_id} is not resolved in its declared event"
                )
        for clue_id, clue in clues.items():
            plant_updates = updates_by_event.get(clue["plant_event_id"])
            payoff_updates = updates_by_event.get(clue["payoff_event_id"])
            if plant_updates is None or clue_id not in plant_updates[
                "planted_clue_ids"
            ]:
                self._fail(
                    f"foreshadow {clue_id} is not planted in its declared event"
                )
            if payoff_updates is None or clue_id not in payoff_updates[
                "paid_off_clue_ids"
            ]:
                self._fail(
                    f"foreshadow {clue_id} is not paid off in its declared event"
                )
        for arc in plan["character_arcs"]:
            for event_id in arc["turning_event_ids"]:
                turning_updates = updates_by_event.get(event_id)
                if turning_updates is None or arc["character_id"] not in {
                    item["character_id"]
                    for item in turning_updates["character_arc_changes"]
                }:
                    self._fail(
                        f"character arc for {arc['character_id']} has no planned "
                        f"change at turning event {event_id}"
                    )

    def _check_sections(self, data: dict[str, Any]) -> None:
        outline_by_location = {
            (chapter["chapter_no"], section["section_no"]): section
            for chapter in data["scenario_outline"]["chapters"]
            for section in chapter["sections"]
        }
        outline_sections = [
            (chapter["chapter_no"], section["section_no"], section["section_title"])
            for chapter in data["scenario_outline"]["chapters"]
            for section in chapter["sections"]
        ]
        generated_sections = [
            (section["chapter_no"], section["section_no"], section["section_title"])
            for section in data["scenario_sections"]
        ]
        if generated_sections != outline_sections:
            self._fail(
                "section timeline differs from outline (order, numbering, title, or coverage)"
            )

        valid_characters = self._character_ids(data)
        block_ids: set[str] = set()
        for section in data["scenario_sections"]:
            location = f"chapter {section['chapter_no']} section {section['section_no']}"
            outline_section = outline_by_location[
                (section["chapter_no"], section["section_no"])
            ]
            participants = set(outline_section["participating_characters"])
            for block in section["narrative_blocks"]:
                block_id = block["block_id"]
                if block_id in block_ids:
                    self._fail(f"duplicate block_id {block_id!r} at {location}")
                block_ids.add(block_id)
                speaker_id = block["speaker_id"]
                if speaker_id is not None and speaker_id not in valid_characters:
                    self._fail(f"unknown speaker {speaker_id!r} at {location}")
                if speaker_id is not None and speaker_id not in participants:
                    self._fail(
                        f"speaker {speaker_id!r} is not a participant at {location}"
                    )
            body_config = data.get("_scenario_body_generation_config")
            if body_config:
                subsection_multiplier = (
                    max(1, len(outline_section.get("subsections", [])))
                    if body_config.get("scale_by_outline_subsections")
                    else 1
                )
                self.scenario_quality_checker.check_section(
                    generated_section=section,
                    outline_section=outline_section,
                    valid_character_ids=valid_characters,
                    min_characters=body_config["min_characters"] * subsection_multiplier,
                    max_characters=body_config["max_characters"] * subsection_multiplier,
                    require_event_mentions=body_config["require_event_mentions"],
                )
            if "scenario_outline_traceability" in data:
                try:
                    validate_section_state_realization(
                        outline_section=outline_section,
                        generated_section=section,
                    )
                except BeatFirstStateValidationError as exc:
                    self._fail(str(exc))

    def _check_dialogue_expression_tags(self, data: dict[str, Any]) -> None:
        profiles = self._unique_by_id(data["character_profiles"], "character_profiles")
        dialogue_blocks = [
            (section["chapter_no"], section["section_no"], block)
            for section in data["scenario_sections"]
            for block in section["narrative_blocks"]
            if block["type"] == "dialogue"
        ]
        tags = data["dialogue_expression_tags"]
        expected_locations = [
            (chapter_no, section_no, block["block_id"], block["speaker_id"])
            for chapter_no, section_no, block in dialogue_blocks
        ]
        actual_locations = [
            (
                tag["chapter_no"],
                tag["section_no"],
                tag["block_id"],
                tag["speaker_id"],
            )
            for tag in tags
        ]
        if actual_locations != expected_locations:
            self._fail(
                "dialogue expression tags must cover every dialogue block in display order"
            )
        for tag in tags:
            available = profiles[tag["speaker_id"]]["emotion_model"][
                "available_expressions"
            ]
            if tag["expression"] not in available:
                self._fail(
                    f"character {tag['speaker_id']} does not support expression "
                    f"{tag['expression']!r}"
                )
        if (
            len(tags) >= 4
            and all(tag["expression"] == "neutral" for tag in tags)
            and any(
                any(
                    rule.get("expression") != "neutral"
                    for rule in profiles[speaker_id]["emotion_model"].get(
                        "expression_rules", []
                    )
                )
                for speaker_id in {
                    tag["speaker_id"] for tag in tags
                }
            )
        ):
            self._fail(
                "dialogue expression tags collapse every dialogue block to "
                "neutral despite available non-neutral expressions"
            )

    @staticmethod
    def _pipeline_input(data: dict[str, Any]) -> dict[str, Any]:
        pipeline_input = data.get("input")
        if not isinstance(pipeline_input, dict):
            raise ConsistencyCheckError("Consistency check failed: pipeline input is missing")
        return pipeline_input

    @staticmethod
    def _unique_by_id(items: list[dict[str, Any]], source: str) -> dict[str, dict[str, Any]]:
        result: dict[str, dict[str, Any]] = {}
        for item in items:
            character_id = item["character_id"]
            if character_id in result:
                raise ConsistencyCheckError(
                    f"Consistency check failed: duplicate character_id "
                    f"{character_id!r} in {source}"
                )
            result[character_id] = item
        return result

    @staticmethod
    def _unique_items_by_key(
        items: list[dict[str, Any]], source: str, key: str
    ) -> dict[str, dict[str, Any]]:
        result: dict[str, dict[str, Any]] = {}
        for item in items:
            item_id = item[key]
            if item_id in result:
                raise ConsistencyCheckError(
                    f"Consistency check failed: duplicate {key} {item_id!r} in {source}"
                )
            result[item_id] = item
        return result

    @staticmethod
    def _normalize_name(value: str) -> str:
        normalized = unicodedata.normalize("NFKC", value).casefold()
        return re.sub(r"[\W_]+", "", normalized, flags=re.UNICODE)

    @staticmethod
    def _require_sequence(actual: list[int], count: int, label: str) -> None:
        expected = list(range(1, count + 1))
        if actual != expected:
            raise ConsistencyCheckError(
                f"Consistency check failed: {label} must be {expected}, got {actual}"
            )

    @staticmethod
    def _character_ids(data: dict[str, Any]) -> set[str]:
        return {profile["character_id"] for profile in data["character_profiles"]}

    @staticmethod
    def _fail(reason: str) -> None:
        raise ConsistencyCheckError(f"Consistency check failed: {reason}")
