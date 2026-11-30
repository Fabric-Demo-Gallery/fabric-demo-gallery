import asyncio
import logging
from collections.abc import Callable
from copy import deepcopy
from functools import lru_cache
from typing import Literal, TypeVar, Union

from pydantic import BaseModel, Field, create_model

from app.authoring import (
    AgentCheckpoint,
    AgentProgress,
    Architecture,
    ArchitectureItem,
    AuthoringError,
    Contract,
    DemoProject,
    fingerprint,
)
from app.authoring_model import AuthoringModel
from app.authoring_store import ProjectStore

ModelResult = TypeVar("ModelResult", bound=BaseModel)
logger = logging.getLogger(__name__)
DesignRole = Literal["scenario", "architect", "data", "rti", "notebook", "report"]
DesignField = Literal["title", "summary", "requirements", "data_design", "expected_results", "assumptions", "prerequisites", "cost_notes"]
ITEM_ROLES = {
    "Lakehouse": "architect", "Notebook": "notebook", "Eventhouse": "rti",
    "KQLDatabase": "rti", "KQLQueryset": "rti", "KQLDashboard": "rti", "Eventstream": "rti",
    "DataPipeline": "notebook", "SemanticModel": "report", "Report": "report",
    "Warehouse": "architect", "Reflex": "rti", "DataAgent": "architect",
    "Ontology": "architect", "Shortcut": "architect",
}
BUILDABLE_TYPES = frozenset({"Lakehouse", "Notebook", "Eventhouse", "KQLDatabase", "KQLQueryset", "KQLDashboard", "Eventstream"})
MAX_DESIGN_REPAIRS = 2
DESIGN_RULES = (
    "This is architecture design BEFORE approval. Do not generate code, queries, scripts, notebooks, or item definitions. "
    "The audience is a business user who may not know Microsoft Fabric. Explain the summary, requirements and expected results in plain business language. "
    "Keep implementation details, table names, receipt paths and technical prerequisites in the technical design fields, not in the business outcomes. "
    "An expected result states what the audience will see and the exact expected value, never an internal file path, query or receipt name. "
    "Preserve explicitly requested public names as labels in clearly synthetic demo data; do not invent a ban on a user-provided public figure's name. "
    "Describe behavior and schemas in prose. Every item needs a stable lowercase identifier and real dependencies. "
    "Use specific, meaningful item names, not placeholders. Keep existing identifiers on revisions. "
    "Use synthetic data with deterministic seeds and measurable expected results. "
    "When the user leaves data volume and timing open, choose a small bounded fixture, not a complete high-frequency simulation. "
    "Specify a fixed start time, interval and sample count once. Let the generator derive the final timestamp; do not duplicate hand-calculated endpoints or potential tick counts in prose. "
    "Do not invent full rosters, per-player totals, extra thresholds or exact metrics that are not needed to demonstrate the requested business story. "
    "Default to a few clear measurable outcomes; preserve additional outcomes only when the user explicitly requests them. "
    "Do not invent permission checks, successful executions, cost figures, or API support. "
    "The deployment adapters initially cover Lakehouse, Notebook, Eventhouse, KQLDatabase, KQLQueryset, KQLDashboard, Eventstream. "
    "KQL dashboards and querysets read only KQLDatabase tables, not Lakehouse tables. Plan every displayed field and metric in the relevant KQL tables. "
    "When needed, include synthetic names and summary fields in existing KQL tables while preserving the user's requested table count. "
    "Other requested item types may be proposed but must be recorded as deployment blockers. "
    "Notebook must depend on its Lakehouse; a KQLDatabase depends on its Eventhouse; RTI queries and dashboards depend on a KQLDatabase. "
    "Dependencies describe CREATION AND BINDING order, not data-flow direction. An Eventstream MUST depend on its destination KQLDatabase. "
    "Lakehouse names must be valid Spark identifiers using only letters, digits and underscores, starting with a letter. "
    "The gallery stages synthetic JSONL files in the declared Lakehouse at Files/data/<table>.jsonl before running notebooks. "
    "Notebooks read these staged files, apply explicit schema types, then write local Delta tables. They do not generate the data again. "
    "The gallery automatically attaches the default Lakehouse. No user code editing, manual binding or manual table creation is required. "
    "The deployment compiler adds validation receipts under Files/authoring-validation. These are files, not extra Fabric items. "
    "For custom streams, the gallery sends a finite frozen synthetic batch via the Eventstream CustomEndpoint's Azure Event Hubs-compatible "
    "connection using AMQP over WebSockets. There is no custom HTTP POST ingest URL or /ingest path. "
    "The adapter explicitly creates typed KQL tables before ingestion and configures the Eventstream route to that existing table. "
    "KQL tables enforce neither primary-key uniqueness nor exactly-once ingestion. Do not promise deduplication by a key. "
    "The gallery creates a new workspace, sends a single finite batch without automatic send retries, and verifies actual row counts. "
    "Every expected result needs a single-table numeric/string/bool scalar check; no joins or user-defined functions are supported in this pilot. "
    "Fixed synthetic values are deterministic without randomness. A seed may be documented but unused; that is not a blocker. "
    "Primary and foreign keys describe logical relationships and generated-data consistency, not enforced Delta or KQL constraints. "
    "Check that totals, sample counts, intervals and thresholds can all hold together before returning a design. "
    "Correct agent-invented values or assumptions when needed; never remove an explicit user requirement to make review pass. "
    "Assign agents by item type: Notebook=notebook; RTI items=rti; Lakehouse=architect; reports and semantic models=report. "
    "Do not add optional components unless they support the user's actual request."
)


class ScenarioBrief(Contract):
    outcome: str = Field(min_length=1, max_length=3000)
    requirements: list[str] = Field(min_length=1, max_length=30)
    assumptions: list[str] = Field(default_factory=list, max_length=20)
    demonstration: list[str] = Field(min_length=1, max_length=20)


class ChangeRoute(Contract):
    roles: list[DesignRole] = Field(min_length=1, max_length=6)
    item_ids: list[str] = Field(default_factory=list, max_length=24)
    fields: list[DesignField] = Field(default_factory=list, max_length=8)
    reason: str = Field(min_length=1, max_length=1000)
    user_question: str = Field(default="", max_length=700)
    conflicting_requirements: list[str] = Field(default_factory=list, max_length=2)


def scoped_route_model(architecture: Architecture) -> type[ChangeRoute]:
    identifiers = tuple(item.id for item in architecture.items)
    return create_model(
        "ScopedChangeRoute", __base__=ChangeRoute,
        item_ids=(list[Literal[identifiers]], Field(default_factory=list, max_length=len(identifiers))),
    )


class DesignPatch(Contract):
    change_summary: str = Field(min_length=1, max_length=2000)
    items: list[ArchitectureItem] = Field(default_factory=list, max_length=24)
    remove_item_ids: list[str] = Field(default_factory=list, max_length=24)
    title: str | None = None
    summary: str | None = None
    requirements: list[str] | None = None
    data_design: str | None = Field(default=None, description="Null when unchanged. Otherwise the COMPLETE replacement data design, including every table, column, type, relationship, count and unaffected definition. Never use shorthand such as columns unchanged or refer to a previous version.")
    expected_results: list[str] | None = Field(default=None, description="Null when unchanged. Otherwise the COMPLETE replacement list of expected results, preserving every unaffected outcome and exact expected value.")
    assumptions: list[str] | None = None
    prerequisites: list[str] | None = None
    cost_notes: list[str] | None = None


class DesignReview(Contract):
    blockers: list[str] = Field(default_factory=list, max_length=20)
    summary: str = Field(min_length=1, max_length=2000)
    question: str = Field(default="", max_length=1000)
    fields: list[DesignField] = Field(default_factory=list, max_length=8)


ROLE_FIELDS = {
    "scenario": {"title", "summary", "requirements", "expected_results", "assumptions"},
    "architect": {"title", "summary", "requirements", "expected_results", "assumptions", "prerequisites", "cost_notes"},
    "data": {"data_design", "expected_results"},
    "rti": {"prerequisites", "cost_notes"},
    "notebook": {"prerequisites", "cost_notes"},
    "report": {"prerequisites", "cost_notes"},
}


@lru_cache(maxsize=6)
def scoped_patch_model(role: str) -> type[BaseModel]:
    names = {"change_summary"} | ROLE_FIELDS[role]
    if role not in {"scenario", "data"}:
        names |= {"items", "remove_item_ids"}
    fields = {name: (DesignPatch.model_fields[name].annotation, deepcopy(DesignPatch.model_fields[name])) for name in sorted(names)}
    return create_model(f"{role.title()}DesignPatch", __base__=Contract, **fields)


def scoped_component_patch_model(role: str, architecture: Architecture, allowed_ids: set[str]) -> type[BaseModel]:
    base = scoped_patch_model(role)
    if role in {"scenario", "data"}:
        return base
    fields = {name: (field.annotation, deepcopy(field)) for name, field in base.model_fields.items() if name not in {"items", "remove_item_ids"}}
    variants = []
    for item in architecture.items:
        if item.id not in allowed_ids:
            continue
        variants.append(create_model(
            f"{role.title()}_{item.id}_Patch", __base__=ArchitectureItem,
            id=(Literal[item.id], ...), item_type=(Literal[item.item_type], ...), agent=(Literal[item.agent], ...),
        ))
    if variants:
        fields["items"] = (list[Union[tuple(variants)]], Field(default_factory=list, max_length=len(variants)))
    return create_model(f"{role.title()}ScopedComponents", __base__=Contract, **fields)


def affected_items(architecture: Architecture, selected: list[str]) -> set[str]:
    identifiers = {item.id for item in architecture.items}
    if not set(selected) <= identifiers:
        raise ValueError("The coordinator selected an unknown item")
    affected = set(selected)
    while True:
        expanded = affected | {item.id for item in architecture.items if affected.intersection(item.depends_on)}
        if expanded == affected:
            return affected
        affected = expanded


def routed_specialists(architecture: Architecture, route: ChangeRoute) -> tuple[set[str], list[str]]:
    selected = affected_items(architecture, route.item_ids)
    roles = list(dict.fromkeys(route.roles))
    if "data_design" in route.fields and "data" not in roles:
        roles.append("data")
    if set(route.fields) & {"title", "summary", "requirements", "assumptions"} and not set(roles) & {"architect", "scenario"}:
        roles.insert(0, "architect")
    if "architect" in roles:
        roles = [role for role in roles if role != "scenario"]
    for item in architecture.items:
        if item.id in selected and item.agent not in roles:
            roles.append(item.agent)
    return selected, roles


def apply_design_patch(architecture: Architecture, patch: DesignPatch, role: str, allowed_ids: set[str]) -> Architecture:
    payload = architecture.model_dump()
    originals = {item.id: item for item in architecture.items}
    replacements = {item.id: item for item in patch.items}
    if len(replacements) != len(patch.items):
        raise ValueError("The patch repeats an item identifier")
    removals = set(patch.remove_item_ids)
    if not removals <= allowed_ids or removals.intersection(replacements):
        raise ValueError("Only selected items may be removed, without also replacing them")
    for identifier in removals:
        if role not in {"architect", ITEM_ROLES[originals[identifier].item_type]}:
            raise ValueError("This specialist cannot remove another specialist's item")
    for item in patch.items:
        original = originals.get(item.id)
        if original and original == item:
            continue
        if original and item.id not in allowed_ids:
            raise ValueError("The patch changes an unrelated item")
        if role != "architect" and ITEM_ROLES[item.item_type] != role:
            raise ValueError("This specialist cannot author that item type")
        if role in {"scenario", "data"}:
            raise ValueError("This specialist cannot change the architecture topology")
        item.agent = ITEM_ROLES[item.item_type]
    for key in ("title", "summary", "requirements", "data_design", "expected_results", "assumptions", "prerequisites", "cost_notes"):
        value = getattr(patch, key)
        if value is None or value == payload[key]:
            continue
        if key not in ROLE_FIELDS[role]:
            raise ValueError(f"This specialist cannot change {key}")
        payload[key] = value
    payload["items"] = [replacements.get(item.id, item).model_dump() for item in architecture.items if item.id not in removals]
    payload["items"].extend(item.model_dump() for item in patch.items if item.id not in originals)
    return Architecture.model_validate(payload)


class DesignAgents:
    def __init__(self, store: ProjectStore, model: AuthoringModel):
        self.store = store
        self.model = model

    async def step(
        self, project: DemoProject, role: str, instructions: str, context: dict,
        response_model: type[ModelResult], validate: Callable[[ModelResult], object] | None = None,
        *, reserved_calls: int = 0,
    ) -> ModelResult:
        operation = project.operation_id
        digest = fingerprint({"rules": DESIGN_RULES, "instructions": instructions, "context": context, "schema": response_model.model_json_schema()})
        current = await asyncio.to_thread(self.store.get, project.owner, project.id)
        current.require_operation(operation, "design")
        checkpoint = current.checkpoints.get(role)
        if checkpoint and checkpoint.input_fingerprint == digest:
            result = response_model.model_validate_json(checkpoint.result)
            if validate:
                validate(result)
            return result

        def started(saved):
            saved.require_operation(operation, "design")
            detail = {
                "scenario": "Understanding your goals and what the demo should show.",
                "architect": "Designing the demo and its connected components.",
                "data": "Making the example data and expected results consistent.",
                "notebook": "Checking the data processing design.",
                "rti": "Checking the event and dashboard design.",
                "report": "Checking the reporting design.",
                "reviewer": "Checking the whole proposal before presenting it.",
                "coordinator": "Choosing the specialists needed to update the draft.",
            }.get(role, "Checking the draft.")
            saved.progress.append(AgentProgress(role=role, status="running", detail=detail))
            saved.progress = saved.progress[-80:]

        await asyncio.to_thread(self.store.update, project.owner, project.id, started)
        for attempt in range(2):
            result = await self.model.complete(role, DESIGN_RULES + "\n" + instructions, context, response_model, reserved_calls=reserved_calls)
            try:
                if validate:
                    validate(result)
                break
            except ValueError as error:
                logger.warning("Design validation failed for role=%s attempt=%s: %s", role, attempt + 1, str(error)[:800])
                if attempt:
                    raise AuthoringError(502, "The agents could not finish this draft step after repair. Your brief and saved work are preserved.") from None
                context = {**context, "repair": str(error)[:800], "previous_result": result.model_dump()}

        def completed(saved):
            saved.require_operation(operation, "design")
            saved.checkpoints[role] = AgentCheckpoint(input_fingerprint=digest, result=result.model_dump_json())
            saved.progress.append(AgentProgress(role=role, status="completed", detail="Design output validated and saved."))
            saved.model_calls = self.model.calls
            saved.model_tokens = self.model.tokens_used

        await asyncio.to_thread(self.store.update, project.owner, project.id, completed)
        return result

    async def run(self, project: DemoProject) -> None:
        current = project.current
        request = project.request or project.brief
        summaries = []
        if current:
            architecture = current.architecture.model_copy(deep=True)
            architecture.blockers = []
            route = await self.step(project, "coordinator", (
                "Route this revision to the minimum responsible specialists. Select the existing item IDs affected. "
                "item_ids contains only Fabric component IDs from the schema, never table or column names. For a data-only edit, leave item_ids empty and select data_design in fields. "
                "Topology or dependency changes require architect. Data-only changes require data. "
                "Business story or expected-outcome changes require scenario. Return roles in execution order. "
                "When asked to improve business readability, route summary, requirements, expected_results and assumptions to scenario or architect; keep technical facts in data_design. "
                "Also list EVERY top-level architecture field whose text must change in fields. "
                "Only data can edit data_design, even when the requested change concerns a Notebook or Eventstream. "
                "Keep reason to one short sentence under 400 characters; do not repeat the draft or findings. "
                "Assumptions and summary require architect or scenario, not a workload specialist. "
                "If the user asks to correct contradictory statements throughout the design, include each affected field owner. "
                "Changing a component's behavior requires its item's specialist. Do not select unrelated roles."
            ), {"request": request, "architecture": architecture.model_dump(), "field_permissions": {role: sorted(fields) for role, fields in ROLE_FIELDS.items()}}, scoped_route_model(architecture),
                lambda result: affected_items(architecture, result.item_ids))
            selected, roles = routed_specialists(architecture, route)
            summaries.append(route.reason)
        else:
            brief = await self.step(project, "scenario", "Clarify the business outcome and measurable demo story, using explicit assumptions instead of unnecessary questions.", {"brief": request}, ScenarioBrief)
            architecture = await self.step(project, "architect", "Propose a complete, connected Fabric architecture that fulfills this brief.", {"brief": project.brief, "scenario": brief.model_dump()}, Architecture)
            for item in architecture.items:
                item.agent = ITEM_ROLES[item.item_type]
            selected = {item.id for item in architecture.items}
            roles = ["data"] + list(dict.fromkeys(item.agent for item in architecture.items if item.agent in {"rti", "notebook", "report"}))

        used = ["coordinator"] if current else ["scenario", "architect"]
        findings = []
        for repair_round in range(MAX_DESIGN_REPAIRS + 1):
            for index, role in enumerate(roles):
                allowed = selected if role == "architect" else {item.id for item in architecture.items if item.id in selected and ITEM_ROLES[item.item_type] == role}
                instructions = (
                    f"Refine only your {role} responsibilities for the request. "
                    f"You may change these design fields: {', '.join(sorted(ROLE_FIELDS[role]))}. "
                    "Return a patch, not a replacement architecture. Use null for untouched fields and empty arrays for unchanged items. "
                    "Every non-null text field or list replaces that ENTIRE field. Include its full corrected content and retain all unaffected details; never return only the changed paragraph. "
                    "Do not use placeholders such as columns unchanged, same as before, or see previous design. Keep the complete schemas when editing data_design. "
                    "Preserve unrelated content exactly. Only update or remove the supplied allowed item IDs; add items only when required by the request. "
                    "For data design, specify tables, columns, types, logical keys, seed, counts and known incidents in prose. "
                    "Resolve supplied review findings using the original brief and latest request as the source of truth. "
                    "Fix conflicting agent-invented details without changing the user's goals. Preserve the proposed components during automatic repairs. "
                    "For summary, requirements and expected_results, describe the business outcome with its expected numbers, not receipt filenames, query syntax or internal identifiers. "
                    "If a finding is mistaken, explain why in change_summary rather than introducing an unnecessary change."
                )
                context = {"brief": project.brief, "request": request, "architecture": architecture.model_dump(), "allowed_item_ids": sorted(allowed), "review_findings": findings, "repair_round": repair_round}

                def validate_patch(candidate, current=architecture, specialist=role, identifiers=allowed):
                    updated = apply_design_patch(current, DesignPatch.model_validate(candidate.model_dump()), specialist, identifiers)
                    if repair_round and [(item.id, item.name, item.item_type) for item in updated.items] != [(item.id, item.name, item.item_type) for item in current.items]:
                        raise ValueError("Automatic repairs must preserve the proposed components; fix the inconsistent details instead.")
                    return updated

                response_type = scoped_component_patch_model(role, architecture, allowed) if not current or repair_round else scoped_patch_model(role)
                result = await self.step(project, role, instructions, context, response_type, validate_patch, reserved_calls=len(roles) - index)
                patch = DesignPatch.model_validate(result.model_dump())
                architecture = apply_design_patch(architecture, patch, role, allowed)
                selected |= {item.id for item in patch.items}
                summaries.append(patch.change_summary)
                used.append(role)

            architecture.blockers = []
            review = await self.step(project, "reviewer", (
                "Review the architecture for unmet requirements, impossible dependencies, inconsistent data designs, "
                "or contradictory expected results. Return concrete blocking issues only, not speculative preferences. "
                "The adapter facts in the system instructions are authoritative. Do not invent additional API restrictions. "
                "A blocker must identify actual conflicting statements or an unsupported capability; a hypothetical future mistake is not a blocker. "
                "List all detected concrete inconsistencies in this review, not one at a time. Do not require additional numerical detail that belongs to later code generation. "
                "For each blocker, name the exact JSON field and quote the conflicting text. In fields, list every top-level field needing correction. "
                "Dependency notes inside data_design require data_design in fields; only the data specialist can edit that text. "
                "Recheck earlier findings against the current draft and withdraw findings that were incorrect or have been resolved. "
                "Check arithmetic before reporting it, including whether cumulative totals equal the sum of increments over the stated sample count and baseline. "
                "Ordinary rounding to the requested decimal places is valid. Verify that explicit public examples requested in the brief were retained with synthetic statistics. "
                "Logical primary/foreign key labels are not claims of platform-enforced constraints. An illustrative list ending in etc. is not a closed enumeration. "
                "Only when the user's explicit business requirements conflict, or a required unsupported feature needs their consent to replace, "
                "set question to one concise business-language choice with feasible options. Otherwise question must be empty. "
                "Never ask the user to resolve agent-invented numbers, schemas, Fabric item types, or implementation details. Those belong in blockers for internal repair. "
                "Do not label ordinary documented tenant prerequisites as architectural errors. Do not demand implementation code during design. "
                "Do not flag fixed deterministic data for an unused seed, demand another statement of an already explicit requirement, "
                "or interpret creation dependencies as streaming directions. Return an empty blockers list when no concrete contradiction remains."
            ), {"brief": project.brief, "latest_request": request, "architecture": architecture.model_dump(), "previous_findings": findings, "repair_round": repair_round}, DesignReview)
            used.append("reviewer")
            unsupported = sorted({item.item_type for item in architecture.items} - BUILDABLE_TYPES)
            findings = list(dict.fromkeys(review.blockers + ([review.question] if review.question else []) + [f"The current demo builder cannot deploy {item_type}." for item_type in unsupported]))
            if not findings:
                break
            if repair_round == MAX_DESIGN_REPAIRS:
                raise AuthoringError(422, "We couldn't finish a consistent proposal after two repair attempts. Your brief is saved and nothing was deployed. Retry to let the agents try again.")

            def validate_repair_route(result):
                affected_items(architecture, result.item_ids)
                if result.user_question:
                    quotes = [quote.strip() for quote in result.conflicting_requirements]
                    if len(set(quotes)) != 2 or any(not quote or not any(quote in source for source in (project.brief, request)) for quote in quotes):
                        raise ValueError("A user decision requires two distinct conflicting requirements quoted exactly from the user's brief or request. Otherwise leave user_question empty and repair the design internally.")

            route = await self.step(project, "coordinator", (
                "Route the draft's review findings to only the specialists needed to resolve them before presenting a proposal. "
                "item_ids contains only Fabric component IDs from the schema, never table or column names. For a missing data field, leave item_ids empty and route data_design to data. "
                "Select affected item IDs and EVERY affected top-level field. data owns data_design; architect or scenario owns summary and assumptions. "
                "Keep reason to one short sentence under 400 characters; the specialists already receive the full findings. "
                "If the same contradictory detail appears in item purposes and data_design, route to both owners. "
                "Preserve explicit user requirements and the proposed components. Do not ask a business user to debug agent-generated details. "
                "Prefer consistent synthetic assumptions when the user left implementation details open. "
                "The reviewer's questions are unverified findings, not decisions already approved for escalation. "
                "Storage locations, missing query fields, denormalization, joins, synthetic values, and dashboard bindings are implementation choices: choose a supported design and route repairs. "
                "Return user_question only if two explicit user requirements genuinely cannot both be satisfied, with conflicting_requirements containing their two exact quotes. "
                "Never quote agent-generated architecture text as a user requirement. The question must be a short business choice, not a description of KQL, columns or table routing. "
                "If the user's intent is achievable, keep user_question empty and conflicting_requirements empty; do not drop requested outcomes to avoid a repair."
            ), {"brief": project.brief, "latest_request": request, "architecture": architecture.model_dump(), "review_findings": findings, "repair_round": repair_round + 1, "field_permissions": {role: sorted(fields) for role, fields in ROLE_FIELDS.items()}}, scoped_route_model(architecture),
                validate_repair_route, reserved_calls=1)
            if route.user_question:
                raise AuthoringError(422, "One choice is needed before we can finish your proposal: " + route.user_question)
            route.fields = list(dict.fromkeys([*route.fields, *review.fields]))
            selected, roles = routed_specialists(architecture, route)
            used.append("coordinator")

        await asyncio.to_thread(self.store.update, project.owner, project.id, lambda saved: saved.publish_architecture(
            project.operation_id, architecture, " ".join(summaries + [review.summary])[:4000], list(dict.fromkeys(used)),
        ))
