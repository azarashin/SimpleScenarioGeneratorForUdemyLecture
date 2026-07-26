from __future__ import annotations

from collections import defaultdict, deque
from dataclasses import asdict, dataclass
from typing import Any, Iterable


DEFERRED_STRUCTURE_REQUIREMENT_CATEGORIES = {"length", "structure"}
BEAT_COVERAGE_REQUIRED_CATEGORIES = {
    "premise",
    "theme",
    "required_event",
    "character",
    "relationship",
    "world_rule",
    "ending_condition",
    "plot_element",
}


@dataclass(frozen=True, slots=True)
class BeatFirstValidationIssue:
    code: str
    artifact: str
    path: str
    message: str
    entity_id: str | None = None

    def to_dict(self) -> dict[str, str | None]:
        return asdict(self)


class BeatFirstValidationError(ValueError):
    def __init__(self, issues: Iterable[BeatFirstValidationIssue]) -> None:
        self.issues = tuple(issues)
        if not self.issues:
            raise ValueError("BeatFirstValidationError requires at least one issue")
        first = self.issues[0]
        suffix = (
            ""
            if len(self.issues) == 1
            else f" (and {len(self.issues) - 1} more issue(s))"
        )
        super().__init__(
            f"Beat-first validation failed: {first.code} at "
            f"{first.artifact}.{first.path}: {first.message}{suffix}"
        )


def validate_story_beat_hierarchy(beats: dict[str, Any]) -> None:
    issues = collect_story_beat_hierarchy_issues(beats)
    if issues:
        raise BeatFirstValidationError(issues)


def collect_story_beat_hierarchy_issues(
    beats: dict[str, Any],
) -> tuple[BeatFirstValidationIssue, ...]:
    beat_by_id: dict[str, dict[str, Any]] = {}
    for beat in beats["beats"]:
        beat_by_id.setdefault(beat["beat_id"], beat)
    major_ids = {
        beat_id
        for beat_id, beat in beat_by_id.items()
        if beat["beat_level"] == "major"
    }
    issues: list[BeatFirstValidationIssue] = []

    def add(
        code: str,
        path: str,
        message: str,
        entity_id: str | None,
    ) -> None:
        issues.append(
            BeatFirstValidationIssue(
                code=code,
                artifact="story-beats",
                path=path,
                message=message,
                entity_id=entity_id,
            )
        )

    if not major_ids:
        add(
            "missing_major_beat",
            "beats",
            "story-beats must contain at least one major beat",
            None,
        )

    for index, beat in enumerate(beats["beats"]):
        beat_id = beat["beat_id"]
        parent_id = beat["parent_major_beat_id"]
        path = f"beats[{index}].parent_major_beat_id"
        participating_ids = beat["participating_character_ids"]
        state_ids = [
            state["character_id"] for state in beat["character_states"]
        ]
        if len(state_ids) != len(set(state_ids)):
            add(
                "duplicate_character_moment_state",
                f"beats[{index}].character_states",
                "character_states must contain each character at most once",
                beat_id,
            )
        missing_state_ids = set(participating_ids) - set(state_ids)
        unknown_state_ids = set(state_ids) - set(participating_ids)
        if missing_state_ids:
            add(
                "missing_character_moment_state",
                f"beats[{index}].character_states",
                (
                    "every participating character requires a moment state: "
                    f"{sorted(missing_state_ids)}"
                ),
                beat_id,
            )
        if unknown_state_ids:
            add(
                "unexpected_character_moment_state",
                f"beats[{index}].character_states",
                (
                    "character_states contains non-participants: "
                    f"{sorted(unknown_state_ids)}"
                ),
                beat_id,
            )
        if beat["beat_level"] == "major":
            if parent_id is not None:
                add(
                    "major_beat_has_parent",
                    path,
                    "a major beat must not reference a parent major beat",
                    beat_id,
                )
            if beat["source_gap_ids"]:
                add(
                    "major_beat_has_source_gap",
                    f"beats[{index}].source_gap_ids",
                    "a major beat must not be generated from a causal gap",
                    beat_id,
                )
            continue
        if parent_id is None:
            add(
                "supporting_beat_missing_parent",
                path,
                "a supporting beat must reference one major beat",
                beat_id,
            )
        if not beat["source_gap_ids"]:
            add(
                "supporting_beat_missing_source_gap",
                f"beats[{index}].source_gap_ids",
                "a supporting beat must reference at least one source gap",
                beat_id,
            )
        elif parent_id == beat_id:
            add(
                "supporting_beat_self_parent",
                path,
                "a supporting beat cannot parent itself",
                beat_id,
            )
        elif parent_id not in beat_by_id:
            add(
                "unknown_parent_major_beat",
                path,
                "parent_major_beat_id references an unknown beat",
                parent_id,
            )
        elif parent_id not in major_ids:
            add(
                "parent_beat_not_major",
                path,
                "parent_major_beat_id must reference a major beat",
                parent_id,
            )
    return tuple(issues)


def validate_major_beat_spine(beats: dict[str, Any]) -> None:
    issues = list(collect_story_beat_hierarchy_issues(beats))
    for index, beat in enumerate(beats["beats"]):
        if beat["beat_level"] != "major":
            issues.append(
                BeatFirstValidationIssue(
                    code="major_spine_contains_supporting_beat",
                    artifact="story-beats",
                    path=f"beats[{index}].beat_level",
                    message="the initial beat spine may contain only major beats",
                    entity_id=beat["beat_id"],
                )
            )
    if issues:
        raise BeatFirstValidationError(issues)


def validate_story_causal_gaps(
    *,
    major_beats: dict[str, Any],
    causal_gaps: dict[str, Any],
) -> None:
    validate_major_beat_spine(major_beats)
    issues: list[BeatFirstValidationIssue] = []
    expected_ids = [beat["beat_id"] for beat in major_beats["beats"]]
    if causal_gaps["requirements_title"] != major_beats["requirements_title"]:
        issues.append(
            BeatFirstValidationIssue(
                code="requirements_title_mismatch",
                artifact="story-causal-gaps",
                path="requirements_title",
                message="requirements_title must match the major beat spine",
            )
        )
    if causal_gaps["major_beat_ids"] != expected_ids:
        issues.append(
            BeatFirstValidationIssue(
                code="major_beat_sequence_mismatch",
                artifact="story-causal-gaps",
                path="major_beat_ids",
                message="major_beat_ids must exactly match the major beat spine",
            )
        )

    expected_pairs = list(zip(expected_ids, expected_ids[1:]))
    assessments = causal_gaps["transition_assessments"]
    if len(assessments) != len(expected_pairs):
        issues.append(
            BeatFirstValidationIssue(
                code="transition_assessment_count_mismatch",
                artifact="story-causal-gaps",
                path="transition_assessments",
                message="every adjacent major-beat transition must be assessed once",
            )
        )
    seen_assessment_ids: set[str] = set()
    seen_gap_ids: set[str] = set()
    for index, assessment in enumerate(assessments):
        assessment_id = assessment["assessment_id"]
        if assessment_id in seen_assessment_ids:
            issues.append(
                BeatFirstValidationIssue(
                    code="duplicate_assessment_id",
                    artifact="story-causal-gaps",
                    path=f"transition_assessments[{index}].assessment_id",
                    message="assessment_id is duplicated",
                    entity_id=assessment_id,
                )
            )
        seen_assessment_ids.add(assessment_id)
        if index < len(expected_pairs):
            actual_pair = (
                assessment["from_major_beat_id"],
                assessment["to_major_beat_id"],
            )
            if actual_pair != expected_pairs[index]:
                issues.append(
                    BeatFirstValidationIssue(
                        code="transition_pair_mismatch",
                        artifact="story-causal-gaps",
                        path=f"transition_assessments[{index}]",
                        message="assessment must follow adjacent major-beat order",
                        entity_id=assessment_id,
                    )
                )
        gap_id = assessment["gap_id"]
        if assessment["status"] == "gap":
            if gap_id is None:
                issues.append(
                    BeatFirstValidationIssue(
                        code="gap_missing_id",
                        artifact="story-causal-gaps",
                        path=f"transition_assessments[{index}].gap_id",
                        message="a gap assessment requires gap_id",
                        entity_id=assessment_id,
                    )
                )
            elif gap_id in seen_gap_ids:
                issues.append(
                    BeatFirstValidationIssue(
                        code="duplicate_gap_id",
                        artifact="story-causal-gaps",
                        path=f"transition_assessments[{index}].gap_id",
                        message="gap_id is duplicated",
                        entity_id=gap_id,
                    )
                )
            if not assessment["gap_types"]:
                issues.append(
                    BeatFirstValidationIssue(
                        code="gap_missing_type",
                        artifact="story-causal-gaps",
                        path=f"transition_assessments[{index}].gap_types",
                        message="a gap assessment requires at least one gap type",
                        entity_id=assessment_id,
                    )
                )
            if not assessment["missing_preconditions"]:
                issues.append(
                    BeatFirstValidationIssue(
                        code="gap_missing_precondition",
                        artifact="story-causal-gaps",
                        path=f"transition_assessments[{index}].missing_preconditions",
                        message="a gap assessment must identify missing preconditions",
                        entity_id=assessment_id,
                    )
                )
            if not assessment["supporting_beat_proposals"]:
                issues.append(
                    BeatFirstValidationIssue(
                        code="gap_missing_proposal",
                        artifact="story-causal-gaps",
                        path=(
                            f"transition_assessments[{index}]."
                            "supporting_beat_proposals"
                        ),
                        message="a gap assessment requires a supporting beat proposal",
                        entity_id=assessment_id,
                    )
                )
            if gap_id is not None:
                seen_gap_ids.add(gap_id)
        elif (
            gap_id is not None
            or assessment["gap_types"]
            or assessment["missing_preconditions"]
            or assessment["supporting_beat_proposals"]
        ):
            issues.append(
                BeatFirstValidationIssue(
                    code="sufficient_transition_has_gap_data",
                    artifact="story-causal-gaps",
                    path=f"transition_assessments[{index}]",
                    message="a sufficient transition must not declare gap repair data",
                    entity_id=assessment_id,
                )
            )
    if issues:
        raise BeatFirstValidationError(issues)


def validate_interpolated_story_beats(
    *,
    major_beats: dict[str, Any],
    causal_gaps: dict[str, Any],
    interpolated_beats: dict[str, Any],
) -> None:
    validate_story_causal_gaps(
        major_beats=major_beats,
        causal_gaps=causal_gaps,
    )
    issues = list(collect_story_beat_hierarchy_issues(interpolated_beats))
    expected_major_beats = major_beats["beats"]
    actual_major_beats = [
        beat
        for beat in interpolated_beats["beats"]
        if beat["beat_level"] == "major"
    ]
    if actual_major_beats != expected_major_beats:
        issues.append(
            BeatFirstValidationIssue(
                code="major_beat_spine_changed",
                artifact="story-beats",
                path="beats",
                message="interpolation must preserve the complete major beat spine",
            )
        )
    valid_gap_ids = {
        assessment["gap_id"]
        for assessment in causal_gaps["transition_assessments"]
        if assessment["status"] == "gap"
    }
    covered_gap_ids: set[str] = set()
    for index, beat in enumerate(interpolated_beats["beats"]):
        for gap_id in beat["source_gap_ids"]:
            if gap_id not in valid_gap_ids:
                issues.append(
                    BeatFirstValidationIssue(
                        code="unknown_source_gap",
                        artifact="story-beats",
                        path=f"beats[{index}].source_gap_ids",
                        message="supporting beat references an unknown causal gap",
                        entity_id=gap_id,
                    )
                )
            else:
                covered_gap_ids.add(gap_id)
    for gap_id in sorted(valid_gap_ids - covered_gap_ids):
        issues.append(
            BeatFirstValidationIssue(
                code="unfilled_causal_gap",
                artifact="story-beats",
                path="beats",
                message="causal gap has no supporting beat",
                entity_id=gap_id,
            )
        )
    if issues:
        raise BeatFirstValidationError(issues)


def validate_beat_first_artifacts(
    requirements: dict[str, Any],
    beats: dict[str, Any],
    plot: dict[str, Any],
    design: dict[str, Any],
) -> None:
    issues = collect_beat_first_validation_issues(
        requirements=requirements,
        beats=beats,
        plot=plot,
        design=design,
    )
    if issues:
        raise BeatFirstValidationError(issues)


def collect_beat_first_validation_issues(
    *,
    requirements: dict[str, Any],
    beats: dict[str, Any],
    plot: dict[str, Any],
    design: dict[str, Any],
) -> tuple[BeatFirstValidationIssue, ...]:
    validator = _BeatFirstArtifactValidator(
        requirements=requirements,
        beats=beats,
        plot=plot,
        design=design,
    )
    return validator.collect()


class _BeatFirstArtifactValidator:
    def __init__(
        self,
        *,
        requirements: dict[str, Any],
        beats: dict[str, Any],
        plot: dict[str, Any],
        design: dict[str, Any],
    ) -> None:
        self.requirements = requirements
        self.beats = beats
        self.plot = plot
        self.design = design
        self.issues: list[BeatFirstValidationIssue] = []

    def collect(self) -> tuple[BeatFirstValidationIssue, ...]:
        requirement_by_id = self._index_unique(
            self.requirements["requirements"],
            id_field="requirement_id",
            artifact="story-requirements",
            collection_path="requirements",
        )
        beat_by_id = self._index_unique(
            self.beats["beats"],
            id_field="beat_id",
            artifact="story-beats",
            collection_path="beats",
        )
        thread_by_id = self._index_unique(
            self.plot["plot_threads"],
            id_field="thread_id",
            artifact="story-plot",
            collection_path="plot_threads",
        )
        main_beat_ids = list(self.plot["main_beat_ids"])
        main_beat_index = {
            beat_id: index for index, beat_id in enumerate(main_beat_ids)
        }

        self._check_requirements_title()
        self._check_beat_hierarchy()
        self._check_beat_references(
            requirement_by_id=requirement_by_id,
            beat_by_id=beat_by_id,
            thread_by_id=thread_by_id,
        )
        self._check_plot_references_and_graph(
            beat_by_id=beat_by_id,
            main_beat_ids=main_beat_ids,
            main_beat_index=main_beat_index,
        )
        self._check_plot_threads(
            beat_by_id=beat_by_id,
            thread_by_id=thread_by_id,
            main_beat_index=main_beat_index,
        )
        self._check_requirement_coverage(
            requirement_by_id=requirement_by_id,
            beat_by_id=beat_by_id,
        )
        self._check_design(
            beat_by_id=beat_by_id,
            main_beat_index=main_beat_index,
        )
        return tuple(self.issues)

    def _check_beat_hierarchy(self) -> None:
        self.issues.extend(collect_story_beat_hierarchy_issues(self.beats))

    def _check_requirements_title(self) -> None:
        if self.beats["requirements_title"] != self.requirements["title"]:
            self._add(
                code="requirements_title_mismatch",
                artifact="story-beats",
                path="requirements_title",
                entity_id=None,
                message="requirements_title must match story-requirements.title",
            )

    def _check_beat_references(
        self,
        *,
        requirement_by_id: dict[str, dict[str, Any]],
        beat_by_id: dict[str, dict[str, Any]],
        thread_by_id: dict[str, dict[str, Any]],
    ) -> None:
        for beat_index, beat in enumerate(self.beats["beats"]):
            beat_id = beat["beat_id"]
            for ref_index, requirement_id in enumerate(beat["requirement_ids"]):
                if requirement_id not in requirement_by_id:
                    self._add(
                        code="unknown_requirement_reference",
                        artifact="story-beats",
                        path=(
                            f"beats[{beat_index}].requirement_ids[{ref_index}]"
                        ),
                        entity_id=requirement_id,
                        message=f"beat {beat_id!r} references an unknown requirement",
                    )
            for ref_index, thread_id in enumerate(
                beat["affected_plot_thread_ids"]
            ):
                if thread_id not in thread_by_id:
                    self._add(
                        code="unknown_thread_reference",
                        artifact="story-beats",
                        path=(
                            f"beats[{beat_index}].affected_plot_thread_ids"
                            f"[{ref_index}]"
                        ),
                        entity_id=thread_id,
                        message=f"beat {beat_id!r} references an unknown plot thread",
                    )

        if set(beat_by_id) != set(self.plot["main_beat_ids"]):
            missing = set(beat_by_id) - set(self.plot["main_beat_ids"])
            extra = set(self.plot["main_beat_ids"]) - set(beat_by_id)
            if missing:
                self._add(
                    code="main_plot_missing_beats",
                    artifact="story-plot",
                    path="main_beat_ids",
                    entity_id=sorted(missing)[0],
                    message=f"reviewed beats are absent from the main plot: {sorted(missing)}",
                )
            if extra:
                self._add(
                    code="unknown_beat_reference",
                    artifact="story-plot",
                    path="main_beat_ids",
                    entity_id=sorted(extra)[0],
                    message=f"main plot references unknown beats: {sorted(extra)}",
                )

    def _check_plot_references_and_graph(
        self,
        *,
        beat_by_id: dict[str, dict[str, Any]],
        main_beat_ids: list[str],
        main_beat_index: dict[str, int],
    ) -> None:
        self._report_duplicate_scalar_ids(
            values=main_beat_ids,
            artifact="story-plot",
            collection_path="main_beat_ids",
        )
        climax_beat_id = self.plot["climax_beat_id"]
        if climax_beat_id not in beat_by_id:
            self._add(
                code="unknown_beat_reference",
                artifact="story-plot",
                path="climax_beat_id",
                entity_id=climax_beat_id,
                message="climax_beat_id does not exist in story-beats",
            )
        elif climax_beat_id not in main_beat_index:
            self._add(
                code="climax_not_in_main_plot",
                artifact="story-plot",
                path="climax_beat_id",
                entity_id=climax_beat_id,
                message="climax_beat_id must be present in main_beat_ids",
            )

        edges: list[tuple[str, str]] = []
        seen_edges: set[tuple[str, str]] = set()
        for index, link in enumerate(self.plot["causal_links"]):
            cause = link["cause_beat_id"]
            effect = link["effect_beat_id"]
            if cause not in beat_by_id:
                self._add(
                    code="unknown_beat_reference",
                    artifact="story-plot",
                    path=f"causal_links[{index}].cause_beat_id",
                    entity_id=cause,
                    message="causal link cause does not exist in story-beats",
                )
            if effect not in beat_by_id:
                self._add(
                    code="unknown_beat_reference",
                    artifact="story-plot",
                    path=f"causal_links[{index}].effect_beat_id",
                    entity_id=effect,
                    message="causal link effect does not exist in story-beats",
                )
            if cause == effect:
                self._add(
                    code="causal_self_reference",
                    artifact="story-plot",
                    path=f"causal_links[{index}]",
                    entity_id=cause,
                    message="a beat cannot cause itself",
                )
            edge = (cause, effect)
            if edge in seen_edges:
                self._add(
                    code="duplicate_causal_link",
                    artifact="story-plot",
                    path=f"causal_links[{index}]",
                    entity_id=cause,
                    message=f"causal link {cause!r} -> {effect!r} is duplicated",
                )
            else:
                seen_edges.add(edge)
            if cause in main_beat_index and effect in main_beat_index:
                edges.append(edge)
                if main_beat_index[cause] >= main_beat_index[effect]:
                    self._add(
                        code="plot_order_conflict",
                        artifact="story-plot",
                        path=f"causal_links[{index}]",
                        entity_id=cause,
                        message=(
                            f"causal link {cause!r} -> {effect!r} contradicts "
                            "main_beat_ids order"
                        ),
                    )

        valid_main_ids = [
            beat_id for beat_id in main_beat_ids if beat_id in beat_by_id
        ]
        self._check_causal_cycle(valid_main_ids, edges)
        self._check_reachability(valid_main_ids, edges)

    def _check_causal_cycle(
        self,
        nodes: list[str],
        edges: list[tuple[str, str]],
    ) -> None:
        adjacency: dict[str, set[str]] = defaultdict(set)
        indegree = {node: 0 for node in nodes}
        for cause, effect in edges:
            if effect not in adjacency[cause]:
                adjacency[cause].add(effect)
                indegree[effect] += 1
        queue = deque(node for node in nodes if indegree[node] == 0)
        visited = 0
        while queue:
            node = queue.popleft()
            visited += 1
            for effect in adjacency[node]:
                indegree[effect] -= 1
                if indegree[effect] == 0:
                    queue.append(effect)
        if visited != len(nodes):
            cycle_nodes = sorted(node for node, degree in indegree.items() if degree)
            self._add(
                code="causal_cycle",
                artifact="story-plot",
                path="causal_links",
                entity_id=cycle_nodes[0] if cycle_nodes else None,
                message=f"causal graph contains a cycle involving: {cycle_nodes}",
            )

    def _check_reachability(
        self,
        nodes: list[str],
        edges: list[tuple[str, str]],
    ) -> None:
        if not nodes:
            return
        adjacency: dict[str, set[str]] = defaultdict(set)
        for cause, effect in edges:
            adjacency[cause].add(effect)
        initial = nodes[0]
        reachable = {initial}
        queue = deque([initial])
        while queue:
            node = queue.popleft()
            for effect in adjacency[node]:
                if effect not in reachable:
                    reachable.add(effect)
                    queue.append(effect)
        unreachable = set(nodes) - reachable
        if unreachable:
            self._add(
                code="unreachable_beat",
                artifact="story-plot",
                path="main_beat_ids",
                entity_id=sorted(unreachable)[0],
                message=(
                    f"main beats are not reachable from initial beat {initial!r}: "
                    f"{sorted(unreachable)}"
                ),
            )

    def _check_plot_threads(
        self,
        *,
        beat_by_id: dict[str, dict[str, Any]],
        thread_by_id: dict[str, dict[str, Any]],
        main_beat_index: dict[str, int],
    ) -> None:
        thread_memberships: set[tuple[str, str]] = set()
        for thread_index, thread in enumerate(self.plot["plot_threads"]):
            thread_id = thread["thread_id"]
            previous_position = -1
            for beat_index, beat_id in enumerate(thread["beat_ids"]):
                path = f"plot_threads[{thread_index}].beat_ids[{beat_index}]"
                if beat_id not in beat_by_id:
                    self._add(
                        code="unknown_beat_reference",
                        artifact="story-plot",
                        path=path,
                        entity_id=beat_id,
                        message=f"plot thread {thread_id!r} references an unknown beat",
                    )
                    continue
                thread_memberships.add((beat_id, thread_id))
                position = main_beat_index.get(beat_id)
                if position is None:
                    self._add(
                        code="thread_beat_not_in_main_plot",
                        artifact="story-plot",
                        path=path,
                        entity_id=beat_id,
                        message=f"plot thread {thread_id!r} uses a non-main beat",
                    )
                    continue
                if position <= previous_position:
                    self._add(
                        code="thread_order_conflict",
                        artifact="story-plot",
                        path=path,
                        entity_id=beat_id,
                        message=(
                            f"plot thread {thread_id!r} beat order contradicts "
                            "main_beat_ids"
                        ),
                    )
                previous_position = position

        beat_memberships = {
            (beat["beat_id"], thread_id)
            for beat in self.beats["beats"]
            for thread_id in beat["affected_plot_thread_ids"]
            if thread_id in thread_by_id
        }
        for beat_id, thread_id in sorted(beat_memberships - thread_memberships):
            self._add(
                code="thread_membership_mismatch",
                artifact="story-plot",
                path=f"plot_threads[{thread_id}].beat_ids",
                entity_id=beat_id,
                message=(
                    f"beat {beat_id!r} declares thread {thread_id!r}, but the "
                    "thread does not include the beat"
                ),
            )
        for beat_id, thread_id in sorted(thread_memberships - beat_memberships):
            self._add(
                code="thread_membership_mismatch",
                artifact="story-beats",
                path=f"beats[{beat_id}].affected_plot_thread_ids",
                entity_id=beat_id,
                message=(
                    f"thread {thread_id!r} includes beat {beat_id!r}, but the "
                    "beat does not declare that thread"
                ),
            )

        unresolved_ids = list(self.plot["intentionally_unresolved_thread_ids"])
        self._report_duplicate_scalar_ids(
            values=unresolved_ids,
            artifact="story-plot",
            collection_path="intentionally_unresolved_thread_ids",
        )
        for index, thread_id in enumerate(unresolved_ids):
            if thread_id not in thread_by_id:
                self._add(
                    code="unknown_thread_reference",
                    artifact="story-plot",
                    path=f"intentionally_unresolved_thread_ids[{index}]",
                    entity_id=thread_id,
                    message="intentionally unresolved thread does not exist",
                )
        declared_unresolved = {
            thread_id for thread_id in unresolved_ids if thread_id in thread_by_id
        }
        status_unresolved = {
            thread_id
            for thread_id, thread in thread_by_id.items()
            if thread["status"] == "intentionally_unresolved"
        }
        if declared_unresolved != status_unresolved:
            self._add(
                code="thread_status_mismatch",
                artifact="story-plot",
                path="intentionally_unresolved_thread_ids",
                entity_id=None,
                message=(
                    "intentionally_unresolved_thread_ids must exactly match "
                    "plot threads with intentionally_unresolved status"
                ),
            )

    def _check_requirement_coverage(
        self,
        *,
        requirement_by_id: dict[str, dict[str, Any]],
        beat_by_id: dict[str, dict[str, Any]],
    ) -> None:
        coverage_by_id = self._index_unique(
            self.plot["requirement_coverage"],
            id_field="requirement_id",
            artifact="story-plot",
            collection_path="requirement_coverage",
        )
        missing = set(requirement_by_id) - set(coverage_by_id)
        unknown = set(coverage_by_id) - set(requirement_by_id)
        for requirement_id in sorted(missing):
            self._add(
                code="missing_requirement_coverage",
                artifact="story-plot",
                path="requirement_coverage",
                entity_id=requirement_id,
                message="requirement has no coverage decision",
            )
        for requirement_id in sorted(unknown):
            self._add(
                code="unknown_requirement_reference",
                artifact="story-plot",
                path="requirement_coverage",
                entity_id=requirement_id,
                message="coverage decision references an unknown requirement",
            )

        for index, coverage in enumerate(self.plot["requirement_coverage"]):
            requirement_id = coverage["requirement_id"]
            for beat_index, beat_id in enumerate(
                coverage["satisfied_by_beat_ids"]
            ):
                if beat_id not in beat_by_id:
                    self._add(
                        code="unknown_beat_reference",
                        artifact="story-plot",
                        path=(
                            f"requirement_coverage[{index}]."
                            f"satisfied_by_beat_ids[{beat_index}]"
                        ),
                        entity_id=beat_id,
                        message=(
                            f"coverage for {requirement_id!r} references "
                            "an unknown beat"
                        ),
                    )

            requirement = requirement_by_id.get(requirement_id)
            if requirement is None:
                continue
            category = requirement["category"]
            obligation = requirement["obligation"]
            deferred_structure_requirement = (
                category in DEFERRED_STRUCTURE_REQUIREMENT_CATEGORIES
            )
            if (
                obligation == "must"
                and coverage["status"] != "satisfied"
                and not (
                    deferred_structure_requirement
                    and coverage["status"] == "not_applicable"
                )
            ):
                self._add(
                    code="requirement_unsatisfied",
                    artifact="story-plot",
                    path=f"requirement_coverage[{index}].status",
                    entity_id=requirement_id,
                    message=(
                        "hard narrative requirements must be satisfied before "
                        "proceeding; length and structure requirements may be "
                        "deferred to scene and chapter validation"
                    ),
                )
            if (
                obligation == "must"
                and category in BEAT_COVERAGE_REQUIRED_CATEGORIES
                and coverage["status"] == "satisfied"
                and not coverage["satisfied_by_beat_ids"]
            ):
                self._add(
                    code="requirement_unsatisfied",
                    artifact="story-plot",
                    path=(
                        f"requirement_coverage[{index}].satisfied_by_beat_ids"
                    ),
                    entity_id=requirement_id,
                    message="a must requirement cannot be satisfied without a beat",
                )

    def _check_design(
        self,
        *,
        beat_by_id: dict[str, dict[str, Any]],
        main_beat_index: dict[str, int],
    ) -> None:
        for field in ("plot_id", "central_question", "initial_state", "final_state"):
            if self.design[field] != self.plot[field]:
                self._add(
                    code="plot_design_mismatch",
                    artifact="story-design",
                    path=field,
                    entity_id=(
                        self.design[field]
                        if field == "plot_id"
                        else None
                    ),
                    message=f"{field} must match story-plot",
                )

        collections = (
            ("theme_progression", "stage_id"),
            ("character_arcs", "arc_id"),
            ("relationship_arcs", "relationship_arc_id"),
            ("foreshadowing", "foreshadow_id"),
            ("information_reveals", "reveal_id"),
            ("continuity_constraints", "constraint_id"),
            ("scene_assembly_requirements", "assembly_requirement_id"),
        )
        for collection_name, id_field in collections:
            self._index_unique(
                self.design[collection_name],
                id_field=id_field,
                artifact="story-design",
                collection_path=collection_name,
            )

        beat_list_references = (
            ("theme_progression", "beat_ids"),
            ("character_arcs", "turning_beat_ids"),
            ("relationship_arcs", "turning_beat_ids"),
            ("scene_assembly_requirements", "beat_ids"),
        )
        for collection_name, field in beat_list_references:
            for item_index, item in enumerate(self.design[collection_name]):
                for ref_index, beat_id in enumerate(item[field]):
                    self._check_design_beat_reference(
                        beat_id=beat_id,
                        beat_by_id=beat_by_id,
                        path=(
                            f"{collection_name}[{item_index}]."
                            f"{field}[{ref_index}]"
                        ),
                    )

        for index, foreshadow in enumerate(self.design["foreshadowing"]):
            plant = foreshadow["plant_beat_id"]
            payoff = foreshadow["payoff_beat_id"]
            self._check_design_beat_reference(
                beat_id=plant,
                beat_by_id=beat_by_id,
                path=f"foreshadowing[{index}].plant_beat_id",
            )
            self._check_design_beat_reference(
                beat_id=payoff,
                beat_by_id=beat_by_id,
                path=f"foreshadowing[{index}].payoff_beat_id",
            )
            if plant == payoff:
                self._add(
                    code="invalid_foreshadow_order",
                    artifact="story-design",
                    path=f"foreshadowing[{index}]",
                    entity_id=foreshadow["foreshadow_id"],
                    message="foreshadow plant and payoff must use different beats",
                )
            elif (
                plant in main_beat_index
                and payoff in main_beat_index
                and main_beat_index[plant] >= main_beat_index[payoff]
            ):
                self._add(
                    code="invalid_foreshadow_order",
                    artifact="story-design",
                    path=f"foreshadowing[{index}]",
                    entity_id=foreshadow["foreshadow_id"],
                    message="foreshadow plant must precede its payoff",
                )

        for index, reveal in enumerate(self.design["information_reveals"]):
            self._check_design_beat_reference(
                beat_id=reveal["revealed_in_beat_id"],
                beat_by_id=beat_by_id,
                path=f"information_reveals[{index}].revealed_in_beat_id",
            )
        for index, constraint in enumerate(self.design["continuity_constraints"]):
            beat_id = constraint["established_by_beat_id"]
            if beat_id is not None:
                self._check_design_beat_reference(
                    beat_id=beat_id,
                    beat_by_id=beat_by_id,
                    path=(
                        f"continuity_constraints[{index}]."
                        "established_by_beat_id"
                    ),
                )

    def _check_design_beat_reference(
        self,
        *,
        beat_id: str,
        beat_by_id: dict[str, dict[str, Any]],
        path: str,
    ) -> None:
        if beat_id not in beat_by_id:
            self._add(
                code="unknown_beat_reference",
                artifact="story-design",
                path=path,
                entity_id=beat_id,
                message="story-design references an unknown beat",
            )

    def _index_unique(
        self,
        items: list[dict[str, Any]],
        *,
        id_field: str,
        artifact: str,
        collection_path: str,
    ) -> dict[str, dict[str, Any]]:
        indexed: dict[str, dict[str, Any]] = {}
        for index, item in enumerate(items):
            item_id = item[id_field]
            if item_id in indexed:
                self._add(
                    code="duplicate_id",
                    artifact=artifact,
                    path=f"{collection_path}[{index}].{id_field}",
                    entity_id=item_id,
                    message=f"{id_field} {item_id!r} is duplicated",
                )
            else:
                indexed[item_id] = item
        return indexed

    def _report_duplicate_scalar_ids(
        self,
        *,
        values: list[str],
        artifact: str,
        collection_path: str,
    ) -> None:
        seen: set[str] = set()
        for index, value in enumerate(values):
            if value in seen:
                self._add(
                    code="duplicate_id",
                    artifact=artifact,
                    path=f"{collection_path}[{index}]",
                    entity_id=value,
                    message=f"value {value!r} is duplicated",
                )
            seen.add(value)

    def _add(
        self,
        *,
        code: str,
        artifact: str,
        path: str,
        message: str,
        entity_id: str | None,
    ) -> None:
        self.issues.append(
            BeatFirstValidationIssue(
                code=code,
                artifact=artifact,
                path=path,
                message=message,
                entity_id=entity_id,
            )
        )
