"""CREATE / UPDATE / DELETE tools for GA4 Admin settings, behind preview + confirmation.

Every write follows the same flow:

1. Call without ``confirmation_token`` → returns a preview (before/after, warnings,
   irreversibility) and a single-use token valid for 10 minutes. Nothing changes.
2. Call again with the same parameters and the token → a *person* must approve, then the
   change is applied.
   - Deletions and retention reductions also need ``acknowledge_risk=true``.
   - The token alone isn't enough: the agent receives it, and live testing showed an agent
     confirming its own preview without asking. So every change is approved by a person:
     through the client's own form (MCP elicitation, via an SDK resolver that works on the
     2026-07-28 protocol and older ones), or else a native dialog on the user's computer
     (``safety/approval.py``). If neither is possible the change is refused, unless the
     user deliberately set ``TAGLINC_GA4_WRITE_APPROVAL=agent``.
3. A ``pending`` audit entry is written before the change; the outcome is recorded after.
"""

from __future__ import annotations

import json
import re
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Annotated, Any, Final, Literal

import anyio.to_thread
from mcp.server.mcpserver import Context, Elicit, MCPServer
from mcp.server.mcpserver.exceptions import ToolError
from mcp.server.mcpserver.resolve import Resolve
from mcp.types import ToolAnnotations
from pydantic import BaseModel, Field

from taglinc_ga4_mcp.api import Ga4ApiError
from taglinc_ga4_mcp.config import Capability
from taglinc_ga4_mcp.models import WriteOutput
from taglinc_ga4_mcp.safety import AuditError, ConfirmationError
from taglinc_ga4_mcp.tools._common import ToolContext, invalid, run_api, tool_error
from taglinc_ga4_mcp.tools.read import PropertyId

_PARAM_RE: Final = re.compile(r"^[A-Za-z][A-Za-z0-9_]*$")
_DISPLAY_RE: Final = re.compile(r"^[A-Za-z][A-Za-z0-9_ ]*$")
RETENTION_ORDER: Final = (
    "TWO_MONTHS",
    "FOURTEEN_MONTHS",
    "TWENTY_SIX_MONTHS",
    "THIRTY_EIGHT_MONTHS",
    "FIFTY_MONTHS",
)
GA4_360_ONLY: Final = frozenset(RETENTION_ORDER[2:])

CREATE: Final = ToolAnnotations(
    read_only_hint=False, destructive_hint=False, idempotent_hint=False, open_world_hint=True
)
UPDATE: Final = ToolAnnotations(
    read_only_hint=False, destructive_hint=True, idempotent_hint=True, open_world_hint=True
)
DELETE: Final = ToolAnnotations(
    read_only_hint=False, destructive_hint=True, idempotent_hint=False, open_world_hint=True
)

Token = Annotated[
    str | None,
    Field(
        default=None,
        description="Omit to get a preview. Show the preview to the user and wait for their "
        "reply; never pass the token in the same turn as the preview. If they approve, pass "
        "the confirmation_token with exactly the same other parameters. The user is then "
        "asked to approve once more, outside the chat.",
    ),
]
Acknowledge = Annotated[
    bool,
    Field(
        default=False,
        description="Must be true to apply a deletion or a risky change shown in the preview.",
    ),
]


@dataclass
class Plan:
    target: str
    changes: dict[str, Any]
    warnings: list[str] = field(default_factory=list)
    irreversible: bool = False
    needs_ack: bool = False
    strong: bool = False
    no_change: bool = False


class HumanConfirmation(BaseModel):
    confirm: bool = Field(description="Approve this change to Google Analytics?")


def _check_name(value: str, *, label: str, pattern: re.Pattern[str], max_len: int) -> str:
    if not pattern.fullmatch(value) or len(value) > max_len:
        spaces = ", spaces" if pattern is _DISPLAY_RE else ""
        raise invalid(
            f"{label} '{value}' is invalid: start with a letter, use letters, digits{spaces} "
            f"or underscores, max {max_len} characters."
        )
    return value


def ask_human(
    mcp_ctx: Context, confirmation_token: str | None = None
) -> Elicit[HumanConfirmation] | None:
    """Resolver: ask the person only when a change is being applied and the client can.

    Returns None (no question) for previews and for clients without elicitation. If the
    person declines, the SDK aborts the call before the tool body runs, so nothing changes.
    """
    if confirmation_token is None:
        return None
    caps = mcp_ctx.client_capabilities
    if caps is None or caps.elicitation is None:
        return None
    return Elicit(
        "TagLinc GA4 MCP: an AI agent wants to change your Google Analytics property. Approve it?",
        HumanConfirmation,
    )


Human = Annotated[HumanConfirmation | None, Resolve(ask_human)]


def _expires(unix: int) -> str:
    return datetime.fromtimestamp(unix, UTC).isoformat(timespec="seconds")


HumanStatus = Literal["elicitation", "dialog", "agent_only"]


def approval_message(tool: str, plan: Plan, *, demo: bool) -> str:
    """Plain-text summary for the native dialog. Values come from the agent, so it says so."""
    lines = [
        "An AI agent asks to change your Google Analytics property.",
        "",
        f"Action: {tool}",
        f"Target: {plan.target}",
        "Change: " + json.dumps(plan.changes, ensure_ascii=False, default=str),
    ]
    if plan.irreversible:
        lines.append("This can't be undone.")
    lines.extend(f"Warning: {w}" for w in plan.warnings)
    if demo:
        lines.append("(Demo mode: only in-memory demo data changes.)")
    lines += ["", "Approve only if you asked for this change."]
    return "\n".join(lines)


async def _human_approval(
    ctx: ToolContext, human: HumanConfirmation | None, tool: str, plan: Plan
) -> HumanStatus | Literal["declined"]:
    if human is not None:  # the client asked the person (elicitation)
        return "elicitation" if human.confirm else "declined"
    if ctx.settings.write_approval == "agent":
        return "agent_only"
    message = approval_message(tool, plan, demo=ctx.settings.demo)
    decision = await anyio.to_thread.run_sync(ctx.approver.ask, "TagLinc GA4 MCP", message)
    if decision == "approved":
        return "dialog"
    if decision == "declined":
        return "declined"
    raise tool_error(
        Ga4ApiError(
            "permission",
            "Changes need a person's approval, but this client can't ask (no MCP "
            "elicitation) and no approval dialog can be shown here. Nothing was modified.",
            hint="Use a client with MCP elicitation, or run the server on a desktop. To "
            "rely on the agent's confirmation alone, the user can set "
            "TAGLINC_GA4_WRITE_APPROVAL=agent in the client config.",
        )
    )


async def guarded_write(  # noqa: PLR0912 - one branch per safety step, kept linear on purpose
    ctx: ToolContext,
    human: HumanConfirmation | None,
    *,
    tool: str,
    params: dict[str, Any],
    plan_fn: Callable[[], Awaitable[Plan]],
    apply_fn: Callable[[], dict[str, Any]],
    token: str | None,
    acknowledge: bool,
) -> WriteOutput:
    if ctx.auth is not None:
        status = ctx.auth.status()
        if status.state == "needs_reauth":
            raise tool_error(
                Ga4ApiError(
                    "auth",
                    "The stored credential lacks the permission needed for changes "
                    f"({', '.join(status.missing_scopes)}).",
                    hint="Run `taglinc-ga4-mcp auth login` again to grant it.",
                )
            )

    plan = await plan_fn()
    if ctx.settings.demo:
        plan.warnings.insert(
            0, "DEMO MODE: this change only affects in-memory demo data, not Google Analytics."
        )
    base: dict[str, Any] = {
        "action": tool,
        "target": plan.target,
        "changes": plan.changes,
        "warnings": plan.warnings,
        "irreversible": plan.irreversible,
        "requires_acknowledgement": plan.needs_ack,
    }
    if plan.no_change:
        return WriteOutput(status="no_change", **base)

    if token is None:
        new_token, expires = ctx.confirm.issue(tool, params)
        step = (
            "Show this preview to the user and end your turn. Do not apply it until the "
            "user explicitly approves in their own reply. Then call the tool again with the "
            "same parameters and confirmation_token"
        )
        step += " and acknowledge_risk=true." if plan.needs_ack else "."
        return WriteOutput(
            status="preview",
            confirmation_token=new_token,
            expires_at=_expires(expires),
            next_step=step,
            **base,
        )

    if plan.needs_ack and not acknowledge:
        raise invalid(
            "This change needs acknowledge_risk=true (see the preview's warnings). "
            "Your confirmation token is still valid."
        )
    try:
        ctx.confirm.verify(token, tool, params)
    except ConfirmationError as exc:
        raise invalid(str(exc)) from None

    audit = ctx.audit
    profile = ctx.settings.profile
    approval = await _human_approval(ctx, human, tool, plan)
    if approval == "declined":
        if audit is not None:
            audit.record(
                outcome="declined", profile=profile, tool=tool, target=plan.target, params=params
            )
        raise ToolError("The user declined this change. Nothing was modified.")
    human_status: HumanStatus = approval

    audit_id: str | None = None
    if audit is not None:
        try:
            audit_id = audit.record(
                outcome="pending", profile=profile, tool=tool, target=plan.target, params=params
            )
        except AuditError as exc:
            raise tool_error(Ga4ApiError("internal", f"{exc} The change was not made.")) from None

    try:
        result = await anyio.to_thread.run_sync(apply_fn)
    except Ga4ApiError as exc:
        if audit is not None:
            audit.record(
                outcome="failed",
                profile=profile,
                tool=tool,
                target=plan.target,
                params=params,
                audit_id=audit_id,
                error_kind=exc.kind,
            )
        if exc.kind in {"timeout", "unavailable"}:
            exc.hint = (
                "The change may or may not have been applied. Check the current state with a "
                "read tool before trying again."
            )
        raise tool_error(exc) from None

    if audit is not None:
        audit.record(
            outcome="applied",
            profile=profile,
            tool=tool,
            target=plan.target,
            params=params,
            audit_id=audit_id,
        )
    return WriteOutput(
        status="applied",
        result=result,
        audit_id=audit_id,
        human_confirmation=human_status,
        **base,
    )


def register_write_tools(server: MCPServer, ctx: ToolContext) -> None:  # noqa: PLR0915
    client = ctx.client
    caps = ctx.settings.capabilities

    # ---- CREATE ---------------------------------------------------------------------
    if Capability.CREATE in caps:

        @server.tool(
            name="ga4_create_custom_dimension",
            title="Create a GA4 custom dimension",
            description="Create an event-, user- or item-scoped custom dimension. Returns a "
            "preview and confirmation token first; nothing changes until confirmed.",
            annotations=CREATE,
        )
        async def ga4_create_custom_dimension(
            parameter_name: Annotated[str, Field(description="Event/user parameter name.")],
            display_name: str,
            scope: Literal["EVENT", "USER", "ITEM"] = "EVENT",
            description: Annotated[str, Field(default="", max_length=150)] = "",
            disallow_ads_personalization: bool = False,
            property_id: PropertyId = None,
            confirmation_token: Token = None,
            human: Human = None,
        ) -> WriteOutput:
            name = ctx.property_name(property_id)
            _check_name(
                parameter_name,
                label="parameter_name",
                pattern=_PARAM_RE,
                max_len=24 if scope == "USER" else 40,
            )
            _check_name(display_name, label="display_name", pattern=_DISPLAY_RE, max_len=82)
            if disallow_ads_personalization and scope != "USER":
                raise invalid("disallow_ads_personalization only applies to USER scope.")
            body = {
                "parameter_name": parameter_name,
                "display_name": display_name,
                "description": description,
                "scope": scope,
                "disallow_ads_personalization": disallow_ads_personalization,
            }
            params = {"property": name, **body}

            async def plan() -> Plan:
                existing = await run_api(client.list_custom_dimensions, name, max_items=1000)
                for item in existing.items:
                    if item.get("parameter_name") == parameter_name and item.get("scope") == scope:
                        raise invalid(
                            f"A {scope} custom dimension for '{parameter_name}' already exists "
                            f"({item.get('name')})."
                        )
                return Plan(
                    target=f"{name}/customDimensions (new)",
                    changes={"create": body},
                    warnings=[
                        "Custom dimensions only collect data from the time they are created; "
                        "past data is not backfilled.",
                        "GA4 limits the number of custom dimensions per property; creation "
                        "fails if the limit is reached.",
                    ],
                )

            return await guarded_write(
                ctx,
                human,
                tool="ga4_create_custom_dimension",
                params=params,
                plan_fn=plan,
                apply_fn=lambda: client.create_custom_dimension(name, body),
                token=confirmation_token,
                acknowledge=False,
            )

        @server.tool(
            name="ga4_create_custom_metric",
            title="Create a GA4 custom metric",
            description="Create an event-scoped custom metric. Returns a preview and "
            "confirmation token first; nothing changes until confirmed.",
            annotations=CREATE,
        )
        async def ga4_create_custom_metric(
            parameter_name: str,
            display_name: str,
            measurement_unit: Literal[
                "STANDARD",
                "CURRENCY",
                "FEET",
                "METERS",
                "KILOMETERS",
                "MILES",
                "MILLISECONDS",
                "SECONDS",
                "MINUTES",
                "HOURS",
            ] = "STANDARD",
            restricted_metric_types: list[Literal["COST_DATA", "REVENUE_DATA"]] | None = None,
            description: Annotated[str, Field(default="", max_length=150)] = "",
            property_id: PropertyId = None,
            confirmation_token: Token = None,
            human: Human = None,
        ) -> WriteOutput:
            name = ctx.property_name(property_id)
            _check_name(parameter_name, label="parameter_name", pattern=_PARAM_RE, max_len=40)
            _check_name(display_name, label="display_name", pattern=_DISPLAY_RE, max_len=82)
            body: dict[str, Any] = {
                "parameter_name": parameter_name,
                "display_name": display_name,
                "description": description,
                "measurement_unit": measurement_unit,
                "scope": "EVENT",
                "restricted_metric_type": sorted(set(restricted_metric_types or [])),
            }
            params = {"property": name, **body}

            async def plan() -> Plan:
                existing = await run_api(client.list_custom_metrics, name, max_items=1000)
                for item in existing.items:
                    if item.get("parameter_name") == parameter_name:
                        raise invalid(
                            f"A custom metric for '{parameter_name}' already exists "
                            f"({item.get('name')})."
                        )
                return Plan(
                    target=f"{name}/customMetrics (new)",
                    changes={"create": body},
                    warnings=[
                        "Custom metrics only collect data from the time they are created; "
                        "past data is not backfilled."
                    ],
                )

            return await guarded_write(
                ctx,
                human,
                tool="ga4_create_custom_metric",
                params=params,
                plan_fn=plan,
                apply_fn=lambda: client.create_custom_metric(name, body),
                token=confirmation_token,
                acknowledge=False,
            )

        @server.tool(
            name="ga4_create_key_event",
            title="Mark an event as a GA4 key event",
            description="Mark an event name as a key event (conversion). Returns a preview "
            "and confirmation token first; nothing changes until confirmed.",
            annotations=CREATE,
        )
        async def ga4_create_key_event(
            event_name: str,
            counting_method: Literal["ONCE_PER_EVENT", "ONCE_PER_SESSION"] = "ONCE_PER_EVENT",
            property_id: PropertyId = None,
            confirmation_token: Token = None,
            human: Human = None,
        ) -> WriteOutput:
            name = ctx.property_name(property_id)
            _check_name(event_name, label="event_name", pattern=_PARAM_RE, max_len=40)
            body = {"event_name": event_name, "counting_method": counting_method}
            params = {"property": name, **body}

            async def plan() -> Plan:
                existing = await run_api(client.list_key_events, name, max_items=1000)
                for item in existing.items:
                    if item.get("event_name") == event_name:
                        raise invalid(
                            f"'{event_name}' is already a key event ({item.get('name')})."
                        )
                return Plan(
                    target=f"{name}/keyEvents (new)",
                    changes={"create": body},
                    warnings=["Only events received after this change count as key events."],
                )

            return await guarded_write(
                ctx,
                human,
                tool="ga4_create_key_event",
                params=params,
                plan_fn=plan,
                apply_fn=lambda: client.create_key_event(name, body),
                token=confirmation_token,
                acknowledge=False,
            )

    # ---- UPDATE ---------------------------------------------------------------------
    if Capability.UPDATE in caps:

        @server.tool(
            name="ga4_update_data_retention",
            title="Change GA4 data retention",
            description="Change how long GA4 keeps event-level data (used by Explorations). "
            "Returns a preview first. Reducing retention needs acknowledge_risk=true.",
            annotations=UPDATE,
        )
        async def ga4_update_data_retention(
            event_data_retention: Literal[
                "TWO_MONTHS",
                "FOURTEEN_MONTHS",
                "TWENTY_SIX_MONTHS",
                "THIRTY_EIGHT_MONTHS",
                "FIFTY_MONTHS",
            ],
            reset_user_data_on_new_activity: bool | None = None,
            property_id: PropertyId = None,
            confirmation_token: Token = None,
            acknowledge_risk: Acknowledge = False,
            human: Human = None,
        ) -> WriteOutput:
            name = ctx.property_name(property_id)
            params = {
                "property": name,
                "event_data_retention": event_data_retention,
                "reset_user_data_on_new_activity": reset_user_data_on_new_activity,
            }
            mask: list[str] = []
            new: dict[str, Any] = {}

            async def plan() -> Plan:
                current = await run_api(client.get_data_retention_settings, name)
                before = {
                    "event_data_retention": current.get("event_data_retention"),
                    "reset_user_data_on_new_activity": current.get(
                        "reset_user_data_on_new_activity"
                    ),
                }
                after = dict(before)
                mask.clear()
                new.clear()
                if before["event_data_retention"] != event_data_retention:
                    after["event_data_retention"] = event_data_retention
                    mask.append("event_data_retention")
                    new["event_data_retention"] = event_data_retention
                if (
                    reset_user_data_on_new_activity is not None
                    and before["reset_user_data_on_new_activity"] != reset_user_data_on_new_activity
                ):
                    after["reset_user_data_on_new_activity"] = reset_user_data_on_new_activity
                    mask.append("reset_user_data_on_new_activity")
                    new["reset_user_data_on_new_activity"] = reset_user_data_on_new_activity
                warnings: list[str] = []
                old = str(before["event_data_retention"])
                reducing = old in RETENTION_ORDER and RETENTION_ORDER.index(
                    event_data_retention
                ) < RETENTION_ORDER.index(old)
                if reducing:
                    warnings.append(
                        "Reducing retention can permanently delete event-level data older than "
                        "the new limit (used by Explorations). Standard aggregated reports are "
                        "not affected."
                    )
                if event_data_retention in GA4_360_ONLY:
                    warnings.append("Retention beyond 14 months is only available on GA4 360.")
                return Plan(
                    target=f"{name}/dataRetentionSettings",
                    changes={"before": before, "after": after},
                    warnings=warnings,
                    irreversible=reducing,
                    needs_ack=reducing,
                    strong=True,
                    no_change=not mask,
                )

            return await guarded_write(
                ctx,
                human,
                tool="ga4_update_data_retention",
                params=params,
                plan_fn=plan,
                apply_fn=lambda: client.update_data_retention_settings(name, new, list(mask)),
                token=confirmation_token,
                acknowledge=acknowledge_risk,
            )

    # ---- DELETE ---------------------------------------------------------------------
    if Capability.DELETE in caps:

        @server.tool(
            name="ga4_archive_custom_dimension",
            title="Archive a GA4 custom dimension",
            description="Archive (permanently remove) a custom dimension. Returns a preview "
            "first; applying needs the token and acknowledge_risk=true.",
            annotations=DELETE,
        )
        async def ga4_archive_custom_dimension(
            custom_dimension_id: Annotated[
                str, Field(description="Numeric ID or properties/N/customDimensions/M.")
            ],
            property_id: PropertyId = None,
            confirmation_token: Token = None,
            acknowledge_risk: Acknowledge = False,
            human: Human = None,
        ) -> WriteOutput:
            name = ctx.property_name(property_id)
            params = {"property": name, "custom_dimension_id": custom_dimension_id}

            async def plan() -> Plan:
                item = await run_api(client.get_custom_dimension, name, custom_dimension_id)
                return Plan(
                    target=str(item.get("name")),
                    changes={"archive": item},
                    warnings=[
                        "Archiving can't be undone. Reports and explorations stop showing this "
                        "dimension."
                    ],
                    irreversible=True,
                    needs_ack=True,
                    strong=True,
                )

            def apply() -> dict[str, Any]:
                return {"archived": client.archive_custom_dimension(name, custom_dimension_id)}

            return await guarded_write(
                ctx,
                human,
                tool="ga4_archive_custom_dimension",
                params=params,
                plan_fn=plan,
                apply_fn=apply,
                token=confirmation_token,
                acknowledge=acknowledge_risk,
            )

        @server.tool(
            name="ga4_archive_custom_metric",
            title="Archive a GA4 custom metric",
            description="Archive (permanently remove) a custom metric. Returns a preview "
            "first; applying needs the token and acknowledge_risk=true.",
            annotations=DELETE,
        )
        async def ga4_archive_custom_metric(
            custom_metric_id: Annotated[
                str, Field(description="Numeric ID or properties/N/customMetrics/M.")
            ],
            property_id: PropertyId = None,
            confirmation_token: Token = None,
            acknowledge_risk: Acknowledge = False,
            human: Human = None,
        ) -> WriteOutput:
            name = ctx.property_name(property_id)
            params = {"property": name, "custom_metric_id": custom_metric_id}

            async def plan() -> Plan:
                item = await run_api(client.get_custom_metric, name, custom_metric_id)
                return Plan(
                    target=str(item.get("name")),
                    changes={"archive": item},
                    warnings=[
                        "Archiving can't be undone. Reports and explorations stop showing this "
                        "metric."
                    ],
                    irreversible=True,
                    needs_ack=True,
                    strong=True,
                )

            def apply() -> dict[str, Any]:
                return {"archived": client.archive_custom_metric(name, custom_metric_id)}

            return await guarded_write(
                ctx,
                human,
                tool="ga4_archive_custom_metric",
                params=params,
                plan_fn=plan,
                apply_fn=apply,
                token=confirmation_token,
                acknowledge=acknowledge_risk,
            )

        @server.tool(
            name="ga4_delete_key_event",
            title="Remove a GA4 key event",
            description="Stop counting an event as a key event (the event itself is kept). "
            "Returns a preview first; applying needs the token and acknowledge_risk=true.",
            annotations=DELETE,
        )
        async def ga4_delete_key_event(
            event_name: Annotated[str, Field(description="Event name, e.g. 'generate_lead'.")],
            property_id: PropertyId = None,
            confirmation_token: Token = None,
            acknowledge_risk: Acknowledge = False,
            human: Human = None,
        ) -> WriteOutput:
            name = ctx.property_name(property_id)
            params = {"property": name, "event_name": event_name}
            found: dict[str, Any] = {}

            async def plan() -> Plan:
                existing = await run_api(client.list_key_events, name, max_items=1000)
                match = next((e for e in existing.items if e.get("event_name") == event_name), None)
                if match is None:
                    raise invalid(f"'{event_name}' is not a key event in {name}.")
                if match.get("deletable") is False:
                    raise invalid(f"GA4 doesn't allow removing the key event '{event_name}'.")
                found.clear()
                found.update(match)
                return Plan(
                    target=str(match.get("name")),
                    changes={"delete": match},
                    warnings=[
                        "Future occurrences of this event stop counting as key events. You can "
                        "mark it again later, but the gap isn't backfilled."
                    ],
                    needs_ack=True,
                    strong=True,
                )

            def apply() -> dict[str, Any]:
                return {"deleted": client.delete_key_event(name, str(found["name"]))}

            return await guarded_write(
                ctx,
                human,
                tool="ga4_delete_key_event",
                params=params,
                plan_fn=plan,
                apply_fn=apply,
                token=confirmation_token,
                acknowledge=acknowledge_risk,
            )
