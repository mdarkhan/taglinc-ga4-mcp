"""Write tools through an in-process MCP client, against a scripted Admin API."""

from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import google.api_core.exceptions as gexc
import mcp.types as mt
import pytest
from google.analytics import admin_v1beta as admin
from mcp import Client
from pydantic import SecretStr

from taglinc_ga4_mcp.api import Ga4Client, RetryPolicy
from taglinc_ga4_mcp.auth import AuthManager
from taglinc_ga4_mcp.auth.scopes import ANALYTICS_READONLY
from taglinc_ga4_mcp.auth.store import CredentialStore, MemoryBackend, StoredCredential
from taglinc_ga4_mcp.config import load_settings
from taglinc_ga4_mcp.safety import AuditLog
from taglinc_ga4_mcp.server import build_server
from tests.integration.test_tools import ScriptedAdmin, ScriptedData, error_of

ALL = "read,analyze,create,update,delete"
WRITE_TOOLS = {
    "ga4_create_custom_dimension",
    "ga4_create_custom_metric",
    "ga4_create_key_event",
    "ga4_update_data_retention",
    "ga4_archive_custom_dimension",
    "ga4_archive_custom_metric",
    "ga4_delete_key_event",
}
PROP = {"property_id": "123"}


@dataclass
class WritableAdmin(ScriptedAdmin):
    mutations: list[tuple[str, dict[str, Any]]] = field(default_factory=list)
    mutate_error: Exception | None = None

    def _mutate(self, method: str, request: dict[str, Any]) -> None:
        self.mutations.append((method, request))
        if self.mutate_error is not None:
            raise self.mutate_error

    def create_custom_dimension(self, request: dict[str, Any], **_: Any) -> Any:
        self._mutate("create_custom_dimension", request)
        body = request["custom_dimension"]
        return admin.CustomDimension(
            name=f"{request['parent']}/customDimensions/77",
            parameter_name=body["parameter_name"],
            display_name=body["display_name"],
            scope=getattr(admin.CustomDimension.DimensionScope, body["scope"]),
        )

    def get_custom_dimension(self, request: dict[str, Any], **_: Any) -> Any:
        return admin.CustomDimension(name=request["name"], parameter_name="plan")

    def archive_custom_dimension(self, request: dict[str, Any], **_: Any) -> None:
        self._mutate("archive_custom_dimension", request)

    def create_custom_metric(self, request: dict[str, Any], **_: Any) -> Any:
        self._mutate("create_custom_metric", request)
        return admin.CustomMetric(name=f"{request['parent']}/customMetrics/5")

    def get_custom_metric(self, request: dict[str, Any], **_: Any) -> Any:
        return admin.CustomMetric(name=request["name"], parameter_name="score")

    def archive_custom_metric(self, request: dict[str, Any], **_: Any) -> None:
        self._mutate("archive_custom_metric", request)

    def create_key_event(self, request: dict[str, Any], **_: Any) -> Any:
        self._mutate("create_key_event", request)
        return admin.KeyEvent(
            name=f"{request['parent']}/keyEvents/9",
            event_name=request["key_event"]["event_name"],
        )

    def delete_key_event(self, request: dict[str, Any], **_: Any) -> None:
        self._mutate("delete_key_event", request)

    def update_data_retention_settings(self, request: dict[str, Any], **_: Any) -> Any:
        self._mutate("update_data_retention_settings", request)
        settings = request["data_retention_settings"]
        return admin.DataRetentionSettings(
            name=settings["name"],
            event_data_retention=getattr(
                admin.DataRetentionSettings.RetentionDuration,
                settings.get("event_data_retention", self.retention),
            ),
        )


def make(
    tmp_path: Path,
    fake: WritableAdmin,
    *,
    caps: str = ALL,
    auth: AuthManager | None = None,
) -> Any:
    settings = load_settings(
        {"TAGLINC_GA4_CAPABILITIES": caps, "TAGLINC_GA4_CONFIG_DIR": str(tmp_path)}
    )
    client = Ga4Client(
        lambda: None,  # type: ignore[arg-type,return-value]
        retry=RetryPolicy(max_attempts=3, sleep=lambda _: None),
        admin_client=fake,
        data_client=ScriptedData(),
    )
    return build_server(settings, auth=auth, client=client)


async def call(server: Any, tool: str, args: dict[str, Any], *, elicitation: Any = None) -> Any:
    async with Client(server, elicitation_callback=elicitation) as client:
        return await client.call_tool(tool, args)


async def preview_then_apply(
    server: Any,
    tool: str,
    args: dict[str, Any],
    *,
    elicitation: Any = None,
    mode: str = "auto",
    **extra: Any,
) -> tuple[Any, Any]:
    async with Client(server, elicitation_callback=elicitation, mode=mode) as client:
        preview = await client.call_tool(tool, args)
        assert preview.is_error is False, preview.content
        token = preview.structured_content["confirmation_token"]
        applied = await client.call_tool(tool, {**args, "confirmation_token": token, **extra})
    return preview.structured_content, applied


def audit_outcomes(tmp_path: Path) -> list[str]:
    return [e["outcome"] for e in AuditLog(tmp_path).read()]


# ---- registration -----------------------------------------------------------------------
@pytest.mark.parametrize(
    ("caps", "expected"),
    [
        ("read,analyze", set()),
        (
            "read,create",
            {"ga4_create_custom_dimension", "ga4_create_custom_metric", "ga4_create_key_event"},
        ),
        ("read,update", {"ga4_update_data_retention"}),
        (ALL, WRITE_TOOLS),
    ],
)
async def test_write_tools_registered_per_group(
    tmp_path: Path, caps: str, expected: set[str]
) -> None:
    async with Client(make(tmp_path, WritableAdmin(), caps=caps)) as client:
        tools = {t.name: t for t in (await client.list_tools()).tools}
    assert set(tools) & WRITE_TOOLS == expected
    for name in expected:
        annotations = tools[name].annotations
        assert annotations is not None and annotations.read_only_hint is False
        if "archive" in name or "delete" in name:
            assert annotations.destructive_hint is True
        assert "human" not in tools[name].input_schema.get("properties", {})


# ---- create ------------------------------------------------------------------------------
DIM_ARGS = {**PROP, "parameter_name": "plan_type", "display_name": "Plan type"}


async def test_create_dimension_preview_then_apply(tmp_path: Path) -> None:
    fake = WritableAdmin()
    preview, applied = await preview_then_apply(
        make(tmp_path, fake), "ga4_create_custom_dimension", DIM_ARGS
    )
    assert preview["status"] == "preview"
    assert preview["changes"]["create"]["parameter_name"] == "plan_type"
    assert preview["expires_at"] and "confirmation_token" in preview["next_step"]
    assert any("backfilled" in w for w in preview["warnings"])

    assert applied.is_error is False
    out = applied.structured_content
    assert out["status"] == "applied"
    assert out["result"]["name"] == "properties/123/customDimensions/77"
    assert out["human_confirmation"] == "dialog"
    assert len(fake.mutations) == 1
    method, request = fake.mutations[0]
    assert method == "create_custom_dimension"
    assert request["parent"] == "properties/123"
    assert request["custom_dimension"]["scope"] == "EVENT"
    assert audit_outcomes(tmp_path) == ["pending", "applied"]


async def test_preview_alone_changes_nothing(tmp_path: Path) -> None:
    fake = WritableAdmin()
    result = await call(make(tmp_path, fake), "ga4_create_custom_dimension", DIM_ARGS)
    assert result.structured_content["status"] == "preview"
    assert fake.mutations == []
    assert audit_outcomes(tmp_path) == []


async def test_token_reuse_and_tampering(tmp_path: Path) -> None:
    fake = WritableAdmin()
    server = make(tmp_path, fake)
    async with Client(server) as client:
        preview = await client.call_tool("ga4_create_custom_dimension", DIM_ARGS)
        token = preview.structured_content["confirmation_token"]
        tampered = await client.call_tool(
            "ga4_create_custom_dimension",
            {**DIM_ARGS, "display_name": "Other", "confirmation_token": token},
        )
        assert "doesn't match" in error_of(tampered)["message"]
        ok = await client.call_tool(
            "ga4_create_custom_dimension", {**DIM_ARGS, "confirmation_token": token}
        )
        assert ok.is_error is False
        reused = await client.call_tool(
            "ga4_create_custom_dimension", {**DIM_ARGS, "confirmation_token": token}
        )
        assert "already used" in error_of(reused)["message"]
    assert len(fake.mutations) == 1


async def test_duplicate_dimension_rejected(tmp_path: Path) -> None:
    fake = WritableAdmin(
        lists={
            "list_custom_dimensions": [
                admin.CustomDimension(
                    name="properties/123/customDimensions/1",
                    parameter_name="plan_type",
                    scope=admin.CustomDimension.DimensionScope.EVENT,
                )
            ]
        }
    )
    error = error_of(await call(make(tmp_path, fake), "ga4_create_custom_dimension", DIM_ARGS))
    assert "already exists" in error["message"]


@pytest.mark.parametrize(
    "bad",
    [
        {"parameter_name": "1bad"},
        {"parameter_name": "x" * 41},
        {"parameter_name": "x" * 25, "scope": "USER"},
        {"display_name": "Bad-name!"},
        {"disallow_ads_personalization": True},
    ],
)
async def test_dimension_input_validation(tmp_path: Path, bad: dict[str, Any]) -> None:
    result = await call(
        make(tmp_path, WritableAdmin()), "ga4_create_custom_dimension", {**DIM_ARGS, **bad}
    )
    assert error_of(result)["kind"] == "invalid_argument"


async def test_create_metric_and_key_event(tmp_path: Path) -> None:
    fake = WritableAdmin(lists={"list_key_events": [admin.KeyEvent(event_name="purchase")]})
    server = make(tmp_path, fake)
    _, metric = await preview_then_apply(
        server,
        "ga4_create_custom_metric",
        {**PROP, "parameter_name": "score", "display_name": "Score"},
    )
    assert metric.structured_content["status"] == "applied"
    _, key_event = await preview_then_apply(
        server, "ga4_create_key_event", {**PROP, "event_name": "generate_lead"}
    )
    assert key_event.structured_content["result"]["event_name"] == "generate_lead"
    dup = await call(server, "ga4_create_key_event", {**PROP, "event_name": "purchase"})
    assert "already a key event" in error_of(dup)["message"]


async def test_write_timeout_is_not_retried(tmp_path: Path) -> None:
    fake = WritableAdmin(mutate_error=gexc.DeadlineExceeded("slow"))
    _, applied = await preview_then_apply(
        make(tmp_path, fake), "ga4_create_custom_dimension", DIM_ARGS
    )
    error = error_of(applied)
    assert error["kind"] == "timeout"
    assert "may or may not" in error["hint"]
    assert len(fake.mutations) == 1  # no automatic retry for writes
    assert audit_outcomes(tmp_path) == ["pending", "failed"]


# ---- update ------------------------------------------------------------------------------
async def test_retention_no_change(tmp_path: Path) -> None:
    out = (
        await call(
            make(tmp_path, WritableAdmin(retention="FOURTEEN_MONTHS")),
            "ga4_update_data_retention",
            {**PROP, "event_data_retention": "FOURTEEN_MONTHS"},
        )
    ).structured_content
    assert out["status"] == "no_change"
    assert out["confirmation_token"] is None


async def test_retention_increase_warns_about_360(tmp_path: Path) -> None:
    fake = WritableAdmin(retention="FOURTEEN_MONTHS")
    preview, applied = await preview_then_apply(
        make(tmp_path, fake),
        "ga4_update_data_retention",
        {**PROP, "event_data_retention": "TWENTY_SIX_MONTHS"},
    )
    assert preview["requires_acknowledgement"] is False
    assert any("360" in w for w in preview["warnings"])
    assert preview["changes"]["before"]["event_data_retention"] == "FOURTEEN_MONTHS"
    assert preview["changes"]["after"]["event_data_retention"] == "TWENTY_SIX_MONTHS"
    assert applied.structured_content["human_confirmation"] == "dialog"
    request = fake.mutations[0][1]
    assert request["update_mask"] == {"paths": ["event_data_retention"]}
    assert request["data_retention_settings"]["name"] == "properties/123/dataRetentionSettings"


async def test_retention_reduction_needs_acknowledgement(tmp_path: Path) -> None:
    fake = WritableAdmin(retention="FOURTEEN_MONTHS")
    args = {**PROP, "event_data_retention": "TWO_MONTHS"}
    async with Client(make(tmp_path, fake)) as client:
        preview = (await client.call_tool("ga4_update_data_retention", args)).structured_content
        assert preview["irreversible"] is True and preview["requires_acknowledgement"] is True
        token = preview["confirmation_token"]
        missing_ack = await client.call_tool(
            "ga4_update_data_retention", {**args, "confirmation_token": token}
        )
        assert "acknowledge_risk" in error_of(missing_ack)["message"]
        assert fake.mutations == []
        applied = await client.call_tool(
            "ga4_update_data_retention",
            {**args, "confirmation_token": token, "acknowledge_risk": True},
        )
    assert applied.structured_content["status"] == "applied"
    assert len(fake.mutations) == 1


# ---- delete + elicitation ----------------------------------------------------------------
def elicit(answer: str, confirm: bool = True) -> Any:
    async def callback(context: Any, params: mt.ElicitRequestParams) -> mt.ElicitResult:
        return mt.ElicitResult(action=answer, content={"confirm": confirm})  # type: ignore[arg-type]

    return callback


ARCHIVE_ARGS = {**PROP, "custom_dimension_id": "42"}


@pytest.mark.parametrize("mode", ["auto", "legacy"])  # 2026-07-28 and the older handshake
async def test_archive_with_elicitation_approved(tmp_path: Path, mode: str) -> None:
    fake = WritableAdmin()
    asked: list[str] = []

    async def approve(context: Any, params: mt.ElicitRequestParams) -> mt.ElicitResult:
        asked.append(params.message)
        return mt.ElicitResult(action="accept", content={"confirm": True})

    preview, applied = await preview_then_apply(
        make(tmp_path, fake),
        "ga4_archive_custom_dimension",
        ARCHIVE_ARGS,
        elicitation=approve,
        mode=mode,
        acknowledge_risk=True,
    )
    assert len(asked) == 1  # asked once, on apply only, never on preview
    assert "change your Google Analytics property" in asked[0]
    assert preview["irreversible"] is True
    assert preview["target"] == "properties/123/customDimensions/42"
    out = applied.structured_content
    assert out["status"] == "applied"
    assert out["human_confirmation"] == "elicitation"
    assert fake.mutations == [
        ("archive_custom_dimension", {"name": "properties/123/customDimensions/42"})
    ]


@pytest.mark.parametrize(
    ("action", "confirm", "audit"),
    [
        # "decline": the SDK aborts before the tool body runs, so nothing is audited.
        ("decline", False, []),
        # "accept" but unticked: the tool body sees confirm=False and records the decline.
        ("accept", False, ["declined"]),
    ],
)
async def test_archive_declined_by_human(
    tmp_path: Path, action: str, confirm: bool, audit: list[str]
) -> None:
    fake = WritableAdmin()
    _, applied = await preview_then_apply(
        make(tmp_path, fake),
        "ga4_archive_custom_dimension",
        ARCHIVE_ARGS,
        elicitation=elicit(action, confirm),
        acknowledge_risk=True,
    )
    assert applied.is_error is True
    assert "decline" in applied.content[0].text
    assert fake.mutations == []
    assert audit_outcomes(tmp_path) == audit


async def test_archive_without_elicitation_support_still_needs_ack(tmp_path: Path) -> None:
    fake = WritableAdmin()
    _, applied = await preview_then_apply(
        make(tmp_path, fake),
        "ga4_archive_custom_metric",
        {**PROP, "custom_metric_id": "5"},
        acknowledge_risk=True,
    )
    assert applied.structured_content["human_confirmation"] == "dialog"
    assert fake.mutations[0][0] == "archive_custom_metric"


async def test_archive_rejects_foreign_resource_name(tmp_path: Path) -> None:
    error = error_of(
        await call(
            make(tmp_path, WritableAdmin()),
            "ga4_archive_custom_dimension",
            {**PROP, "custom_dimension_id": "properties/999/customDimensions/1"},
        )
    )
    assert "does not belong" in error["message"]


async def test_delete_key_event(tmp_path: Path) -> None:
    fake = WritableAdmin(
        lists={
            "list_key_events": [
                admin.KeyEvent(
                    name="properties/123/keyEvents/3", event_name="generate_lead", deletable=True
                ),
                admin.KeyEvent(
                    name="properties/123/keyEvents/4", event_name="purchase", deletable=False
                ),
            ]
        }
    )
    server = make(tmp_path, fake)
    missing = await call(server, "ga4_delete_key_event", {**PROP, "event_name": "nope"})
    assert "not a key event" in error_of(missing)["message"]
    locked = await call(server, "ga4_delete_key_event", {**PROP, "event_name": "purchase"})
    assert "doesn't allow" in error_of(locked)["message"]
    _, applied = await preview_then_apply(
        server,
        "ga4_delete_key_event",
        {**PROP, "event_name": "generate_lead"},
        acknowledge_risk=True,
    )
    assert applied.structured_content["result"] == {"deleted": "properties/123/keyEvents/3"}


# ---- auth + audit guards -----------------------------------------------------------------
async def test_missing_edit_scope_requires_relogin(tmp_path: Path) -> None:
    settings = load_settings(
        {"TAGLINC_GA4_CAPABILITIES": ALL, "TAGLINC_GA4_CONFIG_DIR": str(tmp_path)}
    )
    store = CredentialStore(MemoryBackend(), tmp_path)
    store.put(
        "default",
        StoredCredential(
            kind="oauth_user",
            scopes=[ANALYTICS_READONLY],
            client_id="cid",
            client_secret=SecretStr("s"),
            refresh_token=SecretStr("r"),
        ),
    )
    fake = WritableAdmin()
    server = make(tmp_path, fake, auth=AuthManager(settings, store=store))
    error = error_of(await call(server, "ga4_create_custom_dimension", DIM_ARGS))
    assert error["kind"] == "auth"
    assert "auth login" in error["hint"]
    assert fake.mutations == []


async def test_unwritable_audit_log_blocks_the_change(tmp_path: Path) -> None:
    config_file = tmp_path / "config-is-a-file"
    config_file.write_text("x", encoding="utf-8")
    fake = WritableAdmin()
    _, applied = await preview_then_apply(
        make(config_file, fake), "ga4_create_custom_dimension", DIM_ARGS
    )
    error = error_of(applied)
    assert "change was not made" in error["message"]
    assert fake.mutations == []


# ---- out-of-band approval (native dialog) --------------------------------------------------
async def test_dialog_shows_the_change_and_approves(tmp_path: Path, dialog: Any) -> None:
    fake = WritableAdmin()
    _, applied = await preview_then_apply(
        make(tmp_path, fake), "ga4_create_custom_dimension", DIM_ARGS
    )
    assert applied.structured_content["human_confirmation"] == "dialog"
    title, message = dialog.asked[0]
    assert title == "TagLinc GA4 MCP"
    assert "ga4_create_custom_dimension" in message and "plan_type" in message
    assert "properties/123" in message


async def test_dialog_declined_changes_nothing(tmp_path: Path, dialog: Any) -> None:
    """The case found live: the agent confirms its own preview. The person says no."""
    dialog.answer = "declined"
    fake = WritableAdmin()
    _, applied = await preview_then_apply(
        make(tmp_path, fake), "ga4_create_custom_dimension", DIM_ARGS
    )
    assert applied.is_error is True
    assert "declined" in applied.content[0].text
    assert fake.mutations == []
    assert audit_outcomes(tmp_path) == ["declined"]


async def test_no_way_to_ask_a_person_refuses(tmp_path: Path, dialog: Any) -> None:
    dialog.answer = "unavailable"
    fake = WritableAdmin()
    _, applied = await preview_then_apply(
        make(tmp_path, fake), "ga4_create_custom_dimension", DIM_ARGS
    )
    error = error_of(applied)
    assert error["kind"] == "permission"
    assert "TAGLINC_GA4_WRITE_APPROVAL=agent" in error["hint"]
    assert fake.mutations == []


async def test_elicitation_takes_precedence_over_dialog(tmp_path: Path, dialog: Any) -> None:
    async def approve(context: Any, params: mt.ElicitRequestParams) -> mt.ElicitResult:
        return mt.ElicitResult(action="accept", content={"confirm": True})

    _, applied = await preview_then_apply(
        make(tmp_path, WritableAdmin()),
        "ga4_create_custom_dimension",
        DIM_ARGS,
        elicitation=approve,
    )
    assert applied.structured_content["human_confirmation"] == "elicitation"
    assert dialog.asked == []


async def test_agent_mode_skips_the_dialog_when_chosen(tmp_path: Path, dialog: Any) -> None:
    settings = load_settings(
        {
            "TAGLINC_GA4_CAPABILITIES": ALL,
            "TAGLINC_GA4_CONFIG_DIR": str(tmp_path),
            "TAGLINC_GA4_WRITE_APPROVAL": "agent",
        }
    )
    client = Ga4Client(
        lambda: None,  # type: ignore[arg-type,return-value]
        admin_client=WritableAdmin(),
        data_client=ScriptedData(),
    )
    _, applied = await preview_then_apply(
        build_server(settings, client=client), "ga4_create_custom_dimension", DIM_ARGS
    )
    assert applied.structured_content["human_confirmation"] == "agent_only"
    assert dialog.asked == []


async def test_preview_tells_the_agent_to_wait_for_the_user(tmp_path: Path) -> None:
    preview = (
        await call(make(tmp_path, WritableAdmin()), "ga4_create_custom_dimension", DIM_ARGS)
    ).structured_content
    assert "end your turn" in preview["next_step"]
    assert "explicitly approves" in preview["next_step"]
