"""``hops llm``: the LLM provider keys of the current user, and the project's LLM gateway.

Each key is the user's private Hopsworks secret for that provider, read by the
Hopsworks terminal and by Hopsable. A key is read from stdin only, never from an
argument, and is never printed.

``hops llm gateway`` reads and switches the project's access to external provider
models through its LLM gateway, and prints the gateway's base URLs.
"""

from __future__ import annotations

import json
import sys

import click
from hopsworks.cli import output, session


@click.group("llm")
def llm_group() -> None:
    """Your LLM provider keys, and the project's LLM gateway."""


def _login(ctx: click.Context):
    session.get_project(ctx)
    from hopsworks_common import client  # noqa: PLC0415 - keeps `hops --help` light

    return client._get_instance()


_JSON = {"content-type": "application/json"}
# Connect and read bounds of every call. A key test can take longer: Hopsworks asks the provider up to three
# times, each bounded at 15 s (LlmProviderController.TIMEOUT).
_TIMEOUT = (10, 30)
_TEST_TIMEOUT = (10, 60)


def _providers(rest) -> list[dict]:
    return (
        rest._send_request("GET", ["users", "llm", "providers"], timeout=_TIMEOUT) or []
    )


def _provider(rest, provider: str) -> dict:
    found = next((p for p in _providers(rest) if p.get("id") == provider.lower()), None)
    if found is None:
        raise click.ClickException(
            f"No LLM provider '{provider}'. See `hops llm list`."
        )
    return found


def _stdin_key() -> str:
    if sys.stdin.isatty():
        raise click.ClickException(
            "Pipe the key on stdin, for example: hops llm set anthropic < key.txt"
        )
    key = sys.stdin.read().strip()
    if not key:
        raise click.ClickException("No key on stdin.")
    return key


@llm_group.command("list")
@click.pass_context
def llm_list(ctx: click.Context) -> None:
    """Show each provider and whether a key is saved."""
    providers = _providers(_login(ctx))
    if output.JSON_MODE:
        output.print_json(
            [
                {k: p.get(k) for k in ("id", "label", "hasKey", "models")}
                for p in providers
            ]
        )
        return
    output.print_table(
        ["ID", "PROVIDER", "KEY", "MODELS"],
        [
            [
                p.get("id"),
                p.get("label"),
                "saved" if p.get("hasKey") else "-",
                ", ".join(p.get("models") or []),
            ]
            for p in providers
        ],
    )


@llm_group.command("set")
@click.argument("provider")
@click.pass_context
def llm_set(ctx: click.Context, provider: str) -> None:
    """Test the key on stdin with PROVIDER, then save it as your secret."""
    key = _stdin_key()
    rest = _login(ctx)
    p = _provider(rest, provider)
    verdict = rest._send_request(
        "POST",
        ["users", "llm", "providers", p["id"], "test"],
        headers=_JSON,
        data=json.dumps({"apiKey": key}),
        timeout=_TEST_TIMEOUT,
    )
    if not verdict.get("ok"):
        raise click.ClickException(
            f"Not saved: {verdict.get('message', 'the provider refused the key')}"
        )
    rest._send_request(
        "PUT",
        ["users", "llm", "providers", p["id"], "key"],
        headers=_JSON,
        data=json.dumps({"apiKey": key}),
        timeout=_TIMEOUT,
    )
    if not _provider(rest, p["id"]).get("hasKey"):
        raise click.ClickException(
            f"Hopsworks does not list a {p.get('label')} key after the save."
        )
    output.success("✓ %s key saved", p.get("label"))


@llm_group.command("test")
@click.argument("provider")
@click.pass_context
def llm_test(ctx: click.Context, provider: str) -> None:
    """Test the saved key of PROVIDER with the provider.

    No tokens are spent where the provider lists models.
    """
    rest = _login(ctx)
    p = _provider(rest, provider)
    verdict = rest._send_request(
        "POST",
        ["users", "llm", "providers", p["id"], "test"],
        headers=_JSON,
        data="{}",
        timeout=_TEST_TIMEOUT,
    )
    if output.JSON_MODE:
        output.print_json(verdict)
    elif verdict.get("ok"):
        output.success("✓ %s", verdict.get("message"))
    else:
        raise click.ClickException(
            verdict.get("message", "The provider refused the key.")
        )


@llm_group.command("remove")
@click.argument("provider")
@click.option("--yes", is_flag=True, help="Remove without asking.")
@click.pass_context
def llm_remove(ctx: click.Context, provider: str, yes: bool) -> None:
    """Delete the saved key of PROVIDER (the terminal's too)."""
    rest = _login(ctx)
    p = _provider(rest, provider)
    if not p.get("hasKey"):
        output.info("No %s key saved.", p.get("label"))
        return
    if not yes and not click.confirm(
        f"Delete your {p.get('label')} key? The terminal uses it too.", default=False
    ):
        return
    rest._send_request(
        "DELETE", ["users", "secrets", p["secretName"]], timeout=_TIMEOUT
    )
    if _provider(rest, p["id"]).get("hasKey"):
        raise click.ClickException(f"Hopsworks still lists a {p.get('label')} key.")
    output.success("✓ %s key removed", p.get("label"))


# Why a project's calls to external provider models are blocked, as the LLM gateway's
# externalAccess.reason names it. The keys operator, platform, setup and owner say who holds it.
_BLOCK_KEYS = ("operator", "platform", "setup", "owner")
_BLOCK_REASONS = {
    "credit": "The project's credit is used up.",
    "cap": "The project reached its usage cap for this month.",
    "metering": "Usage metering is behind; calls resume once it catches up.",
    "admin": "A cluster administrator blocked external model calls.",
    "budget": "The project reached its budget.",
    "hold": "Paused by the platform: an account or billing check is pending.",
    "setup": "Model access is being set up.",
    "off": "A Data owner of the project turned access off. `hops llm gateway enable` turns it on.",
}


@llm_group.group("gateway")
def gateway_group() -> None:
    """The project's LLM gateway and its base URLs."""


def _gateway_rest(ctx: click.Context, project: str | None):
    if project:
        session.get_config(ctx).project = project
    return _login(ctx)


def _gateway_request(rest, method: str, *path: str, **kwargs):
    from hopsworks_common.client.exceptions import RestAPIError  # noqa: PLC0415

    try:
        return rest._send_request(
            method,
            ["project", rest._project_id, "serving", "llmGateway", *path],
            timeout=_TIMEOUT,
            **kwargs,
        )
    except RestAPIError as exc:
        status = getattr(exc.response, "status_code", None)
        if status == RestAPIError.STATUS_CODE_NOT_FOUND:
            raise click.ClickException(
                "This Hopsworks cluster does not support LLM gateway access control."
            ) from exc
        if status == RestAPIError.STATUS_CODE_FORBIDDEN and method == "PUT":
            raise click.ClickException(
                "Only the project's Data owner, with an API key that has the SERVING scope, can change access."
            ) from exc
        raise click.ClickException(
            f"Could not reach the LLM gateway: {exc.user_message or exc}"
        ) from exc


_UNAVAILABLE = "Hopsworks could not read it"


def _gateway_state(rest) -> dict:
    gateway = _gateway_request(rest, "GET") or {}
    urls = gateway.get("baseUrls")
    # Hopsworks sends ownerEnabled and externalAccess together, and omits both when it
    # cannot read the block; the base URLs still come. A cluster without access
    # control sends neither.
    if gateway.get("ownerEnabled") is None:
        if not urls:
            raise click.ClickException(
                "This Hopsworks cluster does not support LLM gateway access control."
            )
        access, owner, reason, message, held = "unavailable", None, None, None, None
    else:
        owner = bool(gateway["ownerEnabled"])
        external = gateway.get("externalAccess") or {}
        if external.get("blocked"):
            access, reason = "off", external.get("reason")
            message = _BLOCK_REASONS.get(reason, f"Blocked ({reason}).")
            # Older answers carry only the reason; then no key is named.
            held = next(
                (k for k in _BLOCK_KEYS if reason and external.get(k) == reason),
                next((k for k in _BLOCK_KEYS if external.get(k)), None),
            )
        else:
            access, reason, message, held = "on", None, None, None
    urls = urls or {}
    default = gateway.get("defaultModel") or {}
    return {
        "access": access,
        "ownerEnabled": owner,
        "reason": reason,
        "heldBy": held,
        "message": message,
        "baseUrls": {"openai": urls.get("openai"), "anthropic": urls.get("anthropic")},
        "defaultModel": (
            {"source": default.get("source"), "id": default["id"]}
            if default.get("id")
            else None
        ),
        "defaultRoutable": bool(gateway.get("defaultRoutable")),
        "externalModels": [
            m["name"] for m in gateway.get("externalModels") or [] if m.get("name")
        ],
    }


def _print_state(state: dict) -> None:
    if output.JSON_MODE:
        output.print_json(state)
        return
    if state["access"] == "unavailable":
        rows = [
            ["Access", f"unavailable ({_UNAVAILABLE})"],
            ["Owner switch", "unavailable"],
        ]
    else:
        rows = [
            ["Access", state["access"]],
            ["Owner switch", "on" if state["ownerEnabled"] else "off"],
        ]
    if state["message"]:
        reason = f"{state['reason']}: " if state["reason"] else ""
        if state["heldBy"]:
            reason = f"{state['reason']} ({state['heldBy']}): "
        rows.append(["Blocked", reason + state["message"]])
    rows += [
        ["OpenAI base URL", state["baseUrls"]["openai"] or "-"],
        ["Anthropic base URL", state["baseUrls"]["anthropic"] or "-"],
    ]
    if state["defaultModel"]:
        default = state["defaultModel"]
        source = f" ({default['source']})" if default["source"] else ""
        rows.append(["Default model", default["id"] + source])
        rows.append(["Default routes", "yes" if state["defaultRoutable"] else "no"])
    rows.append(["External models", ", ".join(state["externalModels"]) or "-"])
    output.print_table(["FIELD", "VALUE"], rows)


@gateway_group.command("status")
@click.option("--project", help="Project to show; the active project when not given.")
@click.pass_context
def gateway_status(ctx: click.Context, project: str | None) -> None:
    """Show external model access, base URLs and models."""
    _print_state(_gateway_state(_gateway_rest(ctx, project)))


def _set_access(ctx: click.Context, enabled: bool, project: str | None) -> None:
    state = "on" if enabled else "off"
    rest = _gateway_rest(ctx, project)
    _gateway_request(
        rest,
        "PUT",
        "externalAccess",
        headers=_JSON,
        data=json.dumps({"enabled": enabled}),
    )
    current = _gateway_state(rest)
    if current["access"] == "unavailable":
        raise click.ClickException(
            f"Hopsworks took the change, but the access is unavailable ({_UNAVAILABLE}). "
            "`hops llm gateway status` reads it again."
        )
    if current["ownerEnabled"] != enabled:
        raise click.ClickException(
            f"Hopsworks still reads the owner switch as {'on' if current['ownerEnabled'] else 'off'}."
        )
    output.success("✓ Owner switch %s", state)
    _print_state(current)


@gateway_group.command("enable")
@click.option("--project", help="Project to change; the active project when not given.")
@click.pass_context
def gateway_enable(ctx: click.Context, project: str | None) -> None:
    """Turn on external model access (Data owner only).

    An administrator's block (credit, cap, metering, admin, budget) stays in force
    whatever this switch says.
    """
    _set_access(ctx, True, project)


@gateway_group.command("disable")
@click.option("--project", help="Project to change; the active project when not given.")
@click.pass_context
def gateway_disable(ctx: click.Context, project: str | None) -> None:
    """Turn off external model access (Data owner only)."""
    _set_access(ctx, False, project)
