from __future__ import annotations

import json
import hashlib
from dataclasses import dataclass
from pathlib import Path
from string import Template
from typing import Any

from .prompts import PromptCatalog


@dataclass(frozen=True, slots=True)
class RenderedSectionPrompt:
    text: str
    version: str
    template_hash: str
    rendered_hash: str


class ScenarioSectionPromptBuilder:
    step_name = "step-04-generate-sections"

    def __init__(
        self,
        *,
        catalog: PromptCatalog | None = None,
        schemas_dir: Path | None = None,
    ) -> None:
        self.catalog = catalog or PromptCatalog()
        self.schemas_dir = schemas_dir or Path(__file__).resolve().parent.parent / "schemas"

    def build(
        self,
        *,
        scenario_idea: dict[str, Any],
        character_profiles: list[dict[str, Any]],
        chapter: dict[str, Any],
        section: dict[str, Any],
        subsection: dict[str, Any],
        previous_state: dict[str, Any],
        target_characters: int = 1200,
        min_characters: int = 850,
        max_characters: int = 1600,
        min_dialogue_blocks: int = 6,
        max_dialogue_blocks: int = 14,
        version: str | None = None,
    ) -> RenderedSectionPrompt:
        definition = self.catalog.resolve(self.step_name, version)
        allowed_ids = list(section["participating_characters"])
        profiles_by_id = {
            profile["character_id"]: profile for profile in character_profiles
        }
        known_ids = set(profiles_by_id)
        unknown_ids = set(allowed_ids) - known_ids
        if unknown_ids:
            raise ValueError(
                f"Cannot build section prompt with unknown character IDs: {sorted(unknown_ids)}"
            )
        participating_profiles = [profiles_by_id[item] for item in allowed_ids]

        variables = {
            "scenario_idea_json": self._json(scenario_idea),
            "character_profiles_json": self._json(participating_profiles),
            "chapter_json": self._json(
                {
                    "chapter_no": chapter["chapter_no"],
                    "chapter_title": chapter["chapter_title"],
                    "chapter_goal": chapter["chapter_goal"],
                }
            ),
            "section_json": self._json(section),
            "subsection_json": self._json(subsection),
            "previous_state_json": self._json(previous_state),
            "allowed_character_ids_json": self._json(allowed_ids),
            "output_schema_json": self._json(self._schema_bundle()),
            "target_characters": str(target_characters),
            "min_characters": str(min_characters),
            "max_characters": str(max_characters),
            "min_dialogue_blocks": str(min_dialogue_blocks),
            "max_dialogue_blocks": str(max_dialogue_blocks),
        }
        template_text = definition.text.replace(
            "\n\nPREVIOUS SECTION STATE OR SUMMARY",
            "\n\nTARGET SUBSECTION\n${subsection_json}"
            "\n\nPREVIOUS SECTION STATE OR SUMMARY",
        )
        template_text = template_text.replace(
            "- Include narration and ${min_dialogue_blocks} to "
            "${max_dialogue_blocks} dialogue blocks, in chronological display "
            "order. Treat each conversational turn as a separate dialogue block; "
            "never combine multiple turns into one long speech merely to meet the "
            "length target.\n"
            "- Build the conversation as several purposeful beats (setup, question "
            "or tension, response, clarification or reaction, and progression). "
            "Alternate speakers naturally when multiple participants are present, "
            "and interleave concise narration where actions, pauses, or scene "
            "changes matter.",
            "- Use narration and dialogue only where the scene action and "
            "psychological_focus require them, in chronological display order. "
            "Do not target a dialogue-block count or a fixed conversational "
            "sequence. Interleave narration where actions, pauses, perceptions, "
            "or scene changes materially affect the exchange.",
        )
        template_text = template_text.replace(
            "Continue from PREVIOUS SECTION STATE OR SUMMARY without contradicting "
            "character_locations, possessions, known_information, relationship_changes, "
            "occurred_events, or unresolved_plot_threads. The complete previous_section "
            "is authoritative context.",
            "Continue from PREVIOUS SECTION STATE OR SUMMARY without contradicting "
            "character_locations, possessions, known_information, relationship_changes, "
            "introduced_entities, occurred_events, unresolved_plot_threads, or "
            "explanation_ledger, causal_debt_queue, or recent_context. This compact "
            "cumulative state is authoritative context.\n"
            "- Populate state_updates with every durable fact introduced or changed by "
            "this section. Use character_locations and possessions only for characters "
            "changed here; known_information for durable discoveries; "
            "relationship_changes for durable relationship changes; introduced_entities "
            "for newly established people, places, organizations, objects, or concepts; "
            "unresolved_plot_threads for newly opened questions; resolved_plot_threads "
            "for existing thread strings resolved here; and continuity_summary for a "
            "concise account of the resulting situation needed by the next section. Use "
            "empty arrays or objects when there are no updates.\n"
            "- Treat PREVIOUS SECTION STATE OR SUMMARY.explanation_ledger as a strict "
            "anti-repetition contract. Do not explain an explained_concepts item again. "
            "Do not restage a demonstrated_claims item as the same lesson. Never state "
            "a forbidden_restatements item in narration or dialogue. A previously "
            "explained concept may reappear only through new consequences or choices.\n"
            "- In state_updates, report concepts explicitly explained for the first "
            "time in explained_concepts, claims newly shown through action in "
            "demonstrated_claims, and conclusions that future sections must not state "
            "again in forbidden_restatements. Use concise canonical wording and empty "
            "arrays when none are added.",
        )
        template_text += (
            "\n- Obey every SCENARIO IDEA.story_rules item whose applies_to includes "
            "scenario_body. TARGET SECTION.treatment_type is binding: scene must be dramatized "
            "as a continuous scene; scene_and_montage must anchor the output in a concrete scene "
            "and compress surrounding developments as montage; chronology must present the "
            "planned time progression concisely without inventing an unplanned central scene."
            "\n- Treat PREVIOUS SECTION STATE OR SUMMARY as completed history. Start "
            "after recent_context, never recreate its opening, preparation, discovery, "
            "conversation, or decision.\n"
            "- TARGET SUBSECTION.start_state is already true before the first block. "
            "Do not dramatize it again.\n"
            "- If TARGET SUBSECTION.structural_budget is present, it is binding. "
            "Realize its beat_count, scene_count, state_changes_required, "
            "major_decisions_required, and unresolved_elements_required without padding "
            "the prose. Keep dialogue_ratio and narration_ratio within 0.15 of their "
            "targets by non-whitespace character count. Return structure_metrics with "
            "the realized scene, state-change, and major-decision counts.\n"
            "- Every durable state change must be represented in "
            "state_updates.state_change_evidence. Give it a globally unique "
            "state_change_id, list the affected state fields, cite only completed target "
            "event IDs in evidence_event_ids, and select effective_event_id from that "
            "list. Do not report unsupported changes.\n"
            "- Treat PREVIOUS SECTION STATE OR SUMMARY.causal_debt_queue as runtime "
            "causal authority. Do not manifest scheduled debts early, do not recreate "
            "resolved debts, and preserve pending or intentionally open consequences. "
            "Queue status is advanced by completed event IDs; do not invent queue "
            "updates in state_updates.\n"
            "- TARGET SECTION.scene_location_id, scene_location, scene_activity, scene_phase, "
            "scene_time, and "
            "participant_presence are binding. Keep the prose focused on the declared current "
            "scene activity, narrative phase, relative day, time of day, and plausible duration. "
            "Do not imply that travel, waiting, sleep, investigation, or other work completed "
            "faster than scene_time permits. Realize each participant's scene_role, "
            "current_activity, and participation_status consistently. Observing or waiting "
            "characters must not take over the scene without an event that changes their role; "
            "incapacitated characters cannot speak or perform deliberate actions. Only "
            "in_person participants are physically present there. Treat remote participants "
            "as remote and make their connection method clear. Realize every "
            "entry_explanation naturally in the prose; compare location IDs for continuity, "
            "using location names and descriptions only for prose. If a known prior location differs, "
            "show or clearly establish the planned movement or transition. Never make a "
            "location-unknown or not-yet-introduced character appear without the planned "
            "entry explanation. In state_updates.character_locations, record every in_person "
            "participant with location_id=TARGET SECTION.scene_location_id and the matching "
            "display location; do not move remote participants "
            "there.\n"
            "- Complete TARGET SUBSECTION.state_change during this output and finish in "
            "TARGET SUBSECTION.end_state. A recap or another preparation step is not a "
            "valid state change.\n"
            "- When TARGET SUBSECTION.character_states is present, it is binding for "
            "this moment. Let each "
            "listed character pursue goal according to preferred_choice and "
            "rational_basis, while fear, belief, blind_spot, misunderstanding, and "
            "personal_cost shape what they say, omit, notice, and decide. A character "
            "may use only known_information plus established prior state. Do not turn "
            "one participant into an always-correct lecturer or another into an "
            "irrational obstacle.\n"
            "- TARGET SUBSECTION.psychological_focus is the local interpersonal "
            "contract. For each active character, let protected_self_images, "
            "active_misreadings, and unspoken_material shape interpretation, "
            "omission, gesture, and choice. Keep unspoken_material out of explicit "
            "dialogue. Realize intended_change only when it is non-null, through "
            "observable evidence rather than explanatory narration.\n"
            "- Follow psychological_focus.expression_channel. dialogue and mixed "
            "permit speech; nonverbal must realize the pressure without dialogue; "
            "internal uses viewpoint-sensitive perception or thought; none adds no "
            "interpersonal exchange merely to fill space.\n"
            "- When psychological_focus supplies a conversation_onset, "
            "enter from its concrete activity, observation, prior question, ongoing "
            "exchange, or urgent event before approaching the underlying conflict. "
            "Do not jump directly from outline facts into the underlying topic. Do "
            "not add greetings, small talk, repeated objections, a prescribed number "
            "of turns, or a fixed exchange sequence.\n"
            "- TARGET SECTION.causal_links is binding. Make it unambiguous in the prose who "
            "does what to whom or to what, which prior event or explicit trigger causes the "
            "action, and what observable outcome follows. Do not replace a planned actor, "
            "target, action, cause, or outcome with an unrelated coincidence.\n"
            "- Obey every TARGET SUBSECTION.must_not_repeat item. Treat every event in "
            "PREVIOUS SECTION STATE OR SUMMARY.occurred_events as completed and never "
            "stage it again.\n"
            "- Use at most one brief transition sentence to connect from recent_context; "
            "spend the remaining text on new action, information, choice, or consequence."
            "\n- TARGET SUBSECTION.planned_state_updates is a binding prose contract. "
            "Make every listed location, possession, fact, relationship change, entity, "
            "thread transition, clue transition, and character-arc change observably true "
            "by the end. Copy planned known_information and relationship_changes into "
            "their matching state_updates arrays after realizing them in prose. Report "
            "opened_thread_ids as unresolved_plot_threads and resolved_thread_ids as "
            "resolved_plot_threads. Include planned resulting_state_summary verbatim in "
            "continuity_summary after a concise account of what occurred. Do not merely "
            "mention the planning labels."
            "\n- PREVIOUS SECTION STATE OR SUMMARY.plan_progress records already executed "
            "outline commitments. Never re-plant a planted clue, reopen a completed event, "
            "or repeat a character turning point. Treat occurred_events.causal_link as "
            "authoritative history for who acted, what they affected, and which outcome "
            "already occurred."
            "\n- character_locations and possessions may use only character IDs listed "
            "in CHARACTER PROFILES. Track incidental or dynamically introduced NPCs in "
            "introduced_entities and continuity_summary instead; never create a new "
            "canonical character ID in character state updates."
            "\n- Copy chapter_no, section_no, and section_title exactly from TARGET CHAPTER "
            "and TARGET SECTION. These are immutable identifiers; never translate, shorten, "
            "or paraphrase the section title."
        )
        try:
            text = Template(template_text).substitute(variables)
        except KeyError as exc:
            raise ValueError(
                f"Missing prompt template variable in {self.step_name} "
                f"{definition.version}: {exc.args[0]}"
            ) from exc
        rendered_hash = hashlib.sha256(text.encode("utf-8")).hexdigest()
        return RenderedSectionPrompt(
            text,
            definition.version,
            definition.content_hash,
            rendered_hash,
        )

    def _schema_bundle(self) -> dict[str, Any]:
        sections_schema = self._read_schema("scenario-sections.schema.json")
        return {
            "output": {
                "type": "object",
                "required": ["scenario_sections"],
                "additionalProperties": False,
                "properties": {
                    "scenario_sections": {
                        **sections_schema,
                        "minItems": 1,
                        "maxItems": 1,
                    }
                },
            },
            "common": self._read_schema("common.schema.json"),
        }

    def _read_schema(self, name: str) -> dict[str, Any]:
        return json.loads((self.schemas_dir / name).read_text(encoding="utf-8"))

    @staticmethod
    def _json(value: Any) -> str:
        return json.dumps(value, ensure_ascii=False, indent=2, sort_keys=True)
