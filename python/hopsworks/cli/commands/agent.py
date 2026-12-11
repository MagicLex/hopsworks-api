"""``hops agent`` — Python agent deployment lifecycle.

Agents are server-only deployments (no model attached) created from a local
``.py`` script or a directory with ``pyproject.toml``.
``create`` calls ``ms.deploy_agent`` which builds/uploads the code, provisions
a Python environment from the ``python-agent-pipeline`` base image, and
creates or updates a regular Hopsworks deployment.
The remaining verbs (``info``, ``start``, ``stop``, ``query``, ``logs``,
``delete``) mirror ``hops deployment`` but resolve names through an
agent-only lookup that excludes model-backed deployments.
"""

from __future__ import annotations

import ast
import importlib.util
import json
import os
import re
import uuid
import warnings
from pathlib import Path
from typing import Any

import click
from hopsworks.cli import agent_chat, output, session


@click.group("agent")
def agent_group() -> None:
    """Agents: Python agents served as deployments."""


@agent_group.command("list")
@click.pass_context
def agent_list(ctx: click.Context) -> None:
    """List every agent deployment in the active project.

    \f
    Args:
        ctx: Click context.
    """
    try:
        deployments = _get_model_serving(ctx).get_deployments()
    except click.ClickException:
        raise
    except Exception as exc:  # noqa: BLE001
        if not session.no_models_dataset(exc):
            raise click.ClickException(f"Could not list agents: {exc}") from exc
        deployments = []

    rows = []
    for d in deployments or []:
        if not _is_agent(d):
            continue
        rows.append(
            [
                getattr(d, "id", "?"),
                getattr(d, "name", "?"),
                _predictor_attr(d, "environment", "-"),
                _predictor_attr(d, "script_file", "-"),
                _deployment_status(d),
            ]
        )
    output.print_table(["ID", "NAME", "ENVIRONMENT", "SCRIPT", "STATUS"], rows)


@agent_group.command("info")
@click.argument("name")
@click.pass_context
def agent_info(ctx: click.Context, name: str) -> None:
    """Show details for a single agent.

    \f
    Args:
        ctx: Click context.
        name: Agent name.
    """
    agent = _get_agent(ctx, name)

    if output.JSON_MODE:
        output.print_json(_agent_to_dict(agent))
        return

    rows = [
        ["ID", getattr(agent, "id", "?")],
        ["Name", getattr(agent, "name", "?")],
        ["Environment", _predictor_attr(agent, "environment", "-")],
        ["Script", _predictor_attr(agent, "script_file", "-")],
        ["Serving tool", getattr(agent, "serving_tool", "-")],
        ["Model server", getattr(agent, "model_server", "-")],
        ["API protocol", getattr(agent, "api_protocol", "-")],
        ["Framework", _predictor_attr(agent, "agent_framework", None) or "-"],
        ["Chat contract", _chat_protocol(agent) or "auto-detect"],
        ["LLM", _llm_label(_predictor_attr(agent, "llm", None))],
        ["Description", getattr(agent, "description", "-") or "-"],
        ["Status", _deployment_status(agent)],
    ]
    rows.extend(_git_rows(agent))
    output.print_table(["FIELD", "VALUE"], rows)


@agent_group.command("create")
@click.argument("entry", type=click.Path(exists=True))
@click.option("--name", help="Agent name; defaults to the basename of ENTRY.")
@click.option(
    "--requirements",
    type=click.Path(exists=True),
    help="Local requirements.txt to install into the agent environment.",
)
@click.option(
    "--env",
    "environment",
    help="Python environment name; defaults to the agent name.",
)
@click.option(
    "--upload-dir",
    default="Resources/agents",
    show_default=True,
    help="HopsFS directory under which agent files are placed.",
)
@click.option("--description", default=None, help="Agent description.")
@click.option(
    "--memory",
    type=click.IntRange(min=256),
    default=None,
    help="Memory limit in MB; the platform default otherwise. An agent that loads "
    "a model (e.g. torch and an embedder) needs more than the default 1 GB.",
)
@click.option(
    "--framework",
    type=click.Choice(
        ["langgraph", "llamaindex", "openai_agents", "claude_agents", "custom"]
    ),
    default=None,
    help="Agent framework, which picks the tracing instrumentation; read from "
    "AgentApp(framework=...) in ENTRY when omitted.",
)
@click.option(
    "--chat-contract",
    type=click.Choice(["hopsworks", "openai"]),
    default=None,
    help="How the chat panel talks to the agent; a new AgentApp agent gets "
    "'hopsworks' when omitted, an existing agent keeps its contract.",
)
@click.option(
    "--public-card/--no-public-card",
    default=None,
    help="Whether anyone may read the agent's A2A Agent Card without a credential "
    "(the cluster must allow it); a new agent's card needs one when omitted, an "
    "existing agent keeps its setting.",
)
@click.option(
    "--llm",
    metavar="default|SOURCE:ID",
    callback=lambda _ctx, _param, value: _llm_pick(value),
    help="The model of the project's LLM gateway the agent's code gets in "
    "HOPSWORKS_LLM_MODEL: 'default' for the project default model, or SOURCE:ID "
    "of a model ModelServing.get_llm_models() lists (PROJECT:<deployment>, "
    "SHARED:<project>/<deployment>, EXTERNAL:<provider>/<model>). When omitted, a "
    "new agent follows the project default and an existing agent keeps its model.",
)
@click.pass_context
def agent_create(
    ctx: click.Context,
    entry: str,
    name: str | None,
    requirements: str | None,
    environment: str | None,
    upload_dir: str,
    description: str | None,
    memory: int | None,
    framework: str | None,
    chat_contract: str | None,
    public_card: bool | None,
    llm: dict[str, str] | None,
) -> None:
    """Create (or update) an agent from a local script or package.

    `ENTRY` is a `.py` file or a directory containing `pyproject.toml`.
    On re-runs, the latest code is uploaded and the deployment's predictor is
    rewritten; the running state is left untouched (use `start` or invoke
    `restart` via the SDK to roll a running agent onto new code).

    \f
    Args:
        ctx: Click context.
        entry: Local path to script or package.
        name: Agent name; defaults to the basename of `entry`.
        requirements: Optional `requirements.txt` path.
        environment: Python environment name.
        upload_dir: HopsFS upload directory.
        description: Description string.
        memory: Memory limit in MB.
        framework: Agent framework.
        chat_contract: Chat contract protocol.
        public_card: Whether the Agent Card is readable without a credential.
        llm: The LLM gateway model, as `--llm` parsed it.
    """
    ms = _get_model_serving(ctx)
    # The SDK warns with the backend's notice; it is printed once, on the success line.
    caught: list[warnings.WarningMessage] = []
    try:
        with warnings.catch_warnings(record=True) as caught:
            warnings.simplefilter("always")
            agent = ms.deploy_agent(
                entry=entry,
                name=name,
                requirements=requirements,
                environment=environment,
                upload_dir=upload_dir,
                description=description,
                resources=_memory_limit(memory),
                framework=framework,
                chat_config=chat_contract,
                public_card=public_card,
                llm=llm,
            )
    except Exception as exc:  # noqa: BLE001
        _show_warnings(caught, None)
        raise click.ClickException(
            f"Could not create agent '{name or entry}': {exc}"
        ) from exc

    notice = getattr(agent, "_notice", None)
    notice = notice if isinstance(notice, str) and notice else None
    _show_warnings(caught, notice)
    created = getattr(agent, "name", name or entry)
    if notice:
        output.success("✓ Created agent %s. %s", created, notice)
    else:
        output.success("✓ Created agent %s", created)


@agent_group.command("start")
@click.argument("name")
@click.option(
    "--wait/--no-wait",
    default=True,
    show_default=True,
    help="Wait until the agent is RUNNING.",
)
@click.option(
    "--timeout",
    type=int,
    default=600,
    show_default=True,
    help="Seconds to wait.",
)
@click.pass_context
def agent_start(ctx: click.Context, name: str, wait: bool, timeout: int) -> None:
    """Start an agent and optionally wait for the RUNNING state.

    \f
    Args:
        ctx: Click context.
        name: Agent name.
        wait: Whether to wait for RUNNING.
        timeout: Seconds to wait.
    """
    agent = _get_agent(ctx, name)
    try:
        agent.start(await_running=timeout if wait else 0)
    except Exception as exc:  # noqa: BLE001
        raise click.ClickException(f"Could not start agent '{name}': {exc}") from exc
    output.success("✓ Started agent %s", name)


@agent_group.command("stop")
@click.argument("name")
@click.option(
    "--wait/--no-wait",
    default=True,
    show_default=True,
    help="Wait until the agent is STOPPED.",
)
@click.option(
    "--timeout",
    type=int,
    default=600,
    show_default=True,
    help="Seconds to wait.",
)
@click.pass_context
def agent_stop(ctx: click.Context, name: str, wait: bool, timeout: int) -> None:
    """Stop a running agent.

    \f
    Args:
        ctx: Click context.
        name: Agent name.
        wait: Whether to wait for STOPPED.
        timeout: Seconds to wait.
    """
    agent = _get_agent(ctx, name)
    try:
        agent.stop(await_stopped=timeout if wait else 0)
    except Exception as exc:  # noqa: BLE001
        raise click.ClickException(f"Could not stop agent '{name}': {exc}") from exc
    output.success("✓ Stopped agent %s", name)


@agent_group.command("query")
@click.argument("name")
@click.option(
    "--data",
    help='JSON body to POST, e.g. \'{"prompt": "hello"}\'.',
)
@click.option(
    "--file",
    "file_path",
    type=click.Path(exists=True),
    help="JSON file with the request body.",
)
@click.pass_context
def agent_query(
    ctx: click.Context, name: str, data: str | None, file_path: str | None
) -> None:
    """Send a request to a running agent.

    \f
    Args:
        ctx: Click context.
        name: Agent name.
        data: Inline JSON body.
        file_path: Alternative JSON file source.
    """
    if not data and not file_path:
        raise click.UsageError("Provide --data or --file.")
    payload_str = (
        Path(file_path).read_text(encoding="utf-8") if file_path else (data or "")
    )
    try:
        payload = json.loads(payload_str)
    except json.JSONDecodeError as exc:
        raise click.BadParameter(f"Invalid JSON: {exc}") from exc

    agent = _get_agent(ctx, name)
    try:
        config = _predictor_attr(agent, "chat_config", None) or {}
        if not isinstance(payload, dict):
            raise ValueError("An agent chat request must be a JSON object.")
        if _is_predict_request(payload, config):
            response = agent.predict(data=payload)
        else:
            response = _query_chat(session.get_project(ctx), agent, payload, config)
    except Exception as exc:  # noqa: BLE001
        raise click.ClickException(f"Could not query agent '{name}': {exc}") from exc

    if output.JSON_MODE:
        output.print_json(response)
        return
    if isinstance(response, str):
        # A text or event-stream answer reads as it came.
        click.echo(response)
        return
    click.echo(json.dumps(response, indent=2, default=str))


def _is_predict_request(payload: dict, config: dict) -> bool:
    """Whether `payload` asks for a prediction, rather than holding a chat message in a field named "inputs" or "instances".

    A prediction's inputs are never a string, so without a stored mapping a string goes to chat discovery.
    """
    if "instances" not in payload and "inputs" not in payload:
        return False
    if not config.get("protocol"):
        return not any(
            isinstance(payload.get(key), str) for key in ("instances", "inputs")
        )
    mapped = config.get("protocol") in {"simple", "generic"}
    message = payload.get(config.get("message_field_name"))
    return not (mapped and isinstance(message, str))


def _discover_chat(agent: Any) -> dict[str, Any]:
    """The chat contract the agent announces in its manifest or OpenAPI document, else the Hopsworks chat."""
    from hopsworks_agents.eval.sdk._transport import AgentServingError
    from requests.exceptions import JSONDecodeError

    def read(path: str) -> dict:
        try:
            value = agent._agent_get(path)
        except AgentServingError as exc:
            if exc.status not in (404, 405):
                raise
            return {}
        except JSONDecodeError:
            return {}
        return value if isinstance(value, dict) else {}

    manifest = read(".well-known/hopsworks-agent.json")
    routes = manifest.get("endpoints") or {}
    if routes.get("chat") or manifest.get("protocol_version"):
        return {"protocol": "hopsworks", "path": routes.get("chat") or "/v1/chat"}
    contract = agent_chat.from_openapi(read("openapi.json"))
    return contract or {"protocol": "hopsworks", "path": "/v1/chat"}


def _session_value(value: Any, session_id: str) -> Any:
    """A configured default, where `$SESSION` stands for the id of this request's new session."""
    return session_id if value == "$SESSION" else value


def _mapped_chat_request(config: dict, body: dict) -> tuple[str, dict | None, dict]:
    """Place the message and configured defaults in the endpoint's body or query string."""
    path = config.get("path")
    field = config.get("message_field_name")
    location = config.get("message_field_in")
    if not path or not field or location not in {"body", "query"}:
        raise ValueError(
            "The agent chat mapping requires a path, message field name and location."
        )
    if field not in body and "prompt" in body:
        body[field] = body.pop("prompt")
    extra_body = config.get("extra_body") or {}
    extra_query = config.get("extra_query") or {}
    session_id = str(uuid.uuid4())
    params = {}
    for key, value in extra_query.items():
        default = _session_value(value, session_id)
        is_body_message = key == field and location == "body"
        params[key] = default if is_body_message else body.pop(key, default)
    if location == "query" and field in body:
        params[field] = body.pop(field)
    for key, value in extra_body.items():
        body.setdefault(key, _session_value(value, session_id))
    if location == "query" and not body:
        return path, None, params
    return path, body, params


def _hopsworks_chat_request(agent: Any, config: dict, body: dict) -> str:
    """Put a bare prompt in the Hopsworks chat message, and return the chat path."""
    from hopsworks_agents.eval.sdk.agent import DEFAULT_CHAT_PATH

    if "message" not in body and "prompt" in body:
        body["message"] = {
            "role": "user",
            "content": [{"type": "text", "text": body.pop("prompt")}],
        }
    return config.get("path") or agent._endpoint("chat", DEFAULT_CHAT_PATH)


def _openai_chat_request(agent: Any, config: dict, body: dict) -> str:
    """Put a bare prompt in the OpenAI messages, name the agent as the model, and return the chat path."""
    if "messages" not in body and "prompt" in body:
        body["messages"] = [{"role": "user", "content": body.pop("prompt")}]
    body.setdefault("model", agent.name)
    return config.get("path") or "/v1/chat/completions"


def _chat_request(
    agent: Any, config: dict, body: dict
) -> tuple[str, dict | None, dict | None]:
    """The path, body and query string of a chat request in the agent's protocol."""
    protocol = config["protocol"]
    if protocol == "hopsworks":
        return _hopsworks_chat_request(agent, config, body), body, None
    if protocol == "openai":
        return _openai_chat_request(agent, config, body), body, None
    if protocol in {"simple", "generic"}:
        return _mapped_chat_request(config, body)
    raise ValueError(f"Unsupported agent chat protocol '{protocol}'.")


def _may_answer_text(protocol: str, body: dict | None) -> bool:
    """Whether the endpoint may answer with text or an event stream rather than JSON."""
    if protocol in {"simple", "generic"}:
        return True
    return protocol == "openai" and body.get("stream") is True


def _query_chat(project: Any, deployment: Any, payload: dict, config: dict) -> Any:
    from hopsworks_agents.eval.sdk.agent import Agent
    from requests.exceptions import JSONDecodeError as ResponseJSONDecodeError

    client = project.get_agent_serving()
    agent = Agent(
        client,
        deployment.id,
        serving={
            "name": deployment.name,
            "projectNamespace": deployment.project_namespace,
        },
    )
    if not config.get("protocol"):
        config = _discover_chat(agent)
    path, body, params = _chat_request(agent, config, dict(payload))
    try:
        segments = agent._segments(path)
        if path.endswith("/"):
            segments.append("")
        return client.http.agent_request(
            "POST", segments, json=body, params=params, timeout=120
        )
    except ResponseJSONDecodeError as exc:
        # The SDK tries to decode text and event streams as JSON.
        # Requests keeps the original response in the decoding error.
        if _may_answer_text(config["protocol"], body):
            return exc.doc
        raise


@agent_group.command("logs")
@click.argument("name")
@click.option(
    "--component",
    default="predictor",
    show_default=True,
    help="Component to fetch logs for (predictor, transformer, ...).",
)
@click.option(
    "--tail", type=int, default=100, show_default=True, help="Number of lines."
)
@click.option(
    "--source",
    type=click.Choice(["opensearch", "kubernetes"]),
    default="kubernetes",
    show_default=True,
    help=(
        "kubernetes: live pod logs. opensearch: deprecated; new backends "
        "serve it from the Kubernetes path as well. Logs of stopped agents "
        "are retrieved with --download."
    ),
)
@click.option("--since", help="ISO-8601 lower bound on log timestamp.")
@click.option("--until", help="ISO-8601 upper bound on log timestamp.")
@click.option(
    "--previous",
    is_flag=True,
    help="Read the previous, terminated container: the crash of a predictor that restarted.",
)
@click.option(
    "-f",
    "--follow",
    is_flag=True,
    help="Stream new log lines as they are written (Ctrl-C to stop).",
)
@click.option(
    "--interval",
    type=float,
    default=2.0,
    show_default=True,
    help="Seconds between polls when --follow is set.",
)
@click.option(
    "--download",
    is_flag=True,
    help=(
        "Download the HopsFS log archives written when the agent was "
        "stopped or deleted. Cannot be combined with --follow or --source."
    ),
)
@click.option(
    "--dir",
    "log_dir",
    type=click.Path(file_okay=False),
    help="With --download, the directory to download into, created if missing; "
    "the working directory by default. Keep logs out of a git work tree, such "
    "as an ML system's directory: in the factory, "
    "${HOPSFS_USER_HOME_DIR:-$HOME}/Logs/factory/<slug>.",
)
@click.pass_context
def agent_logs(
    ctx: click.Context,
    name: str,
    component: str,
    tail: int,
    source: str,
    since: str | None,
    until: str | None,
    previous: bool,
    follow: bool,
    interval: float,
    download: bool,
    log_dir: str | None,
) -> None:
    """Read or follow logs from an agent component.

    \f
    Args:
        ctx: Click context.
        name: Agent name.
        component: Component to query (e.g. `predictor`, `transformer`).
        tail: Number of lines.
        source: `kubernetes` or `opensearch` (deprecated).
        since: ISO-8601 lower bound on log timestamp.
        until: ISO-8601 upper bound on log timestamp.
        previous: Read the previous, terminated container.
        follow: Stream new lines instead of returning a one-shot tail.
        interval: Seconds between polls when following.
        download: Download the HopsFS log archives instead of reading pods.
        log_dir: With `--download`, the directory to download into.
    """
    agent = _get_agent(ctx, name)

    if download:
        source_given = (
            ctx.get_parameter_source("source") is not click.core.ParameterSource.DEFAULT
        )
        if follow or source_given:
            raise click.UsageError(
                "--download cannot be combined with --follow or --source."
            )
        try:
            path = None
            if log_dir is not None:
                path = os.path.expanduser(log_dir)
                os.makedirs(path, exist_ok=True)
            local_paths = agent.download_logs(path=path)
        except Exception as exc:  # noqa: BLE001
            raise click.ClickException(
                f"Could not download the logs of agent '{name}': {exc}"
            ) from exc
        if output.JSON_MODE:
            output.print_json({"paths": local_paths})
            return
        for local_path in local_paths:
            click.echo(local_path)
        return

    if follow and previous:
        raise click.UsageError("--previous cannot be combined with --follow.")
    if follow:
        try:
            for chunk in agent.tail_logs(
                component=component,
                interval=interval,
                source=source,
                since=since or "now",
            ):
                click.echo(chunk, nl=False)
        except KeyboardInterrupt:
            return
        except Exception as exc:  # noqa: BLE001
            raise click.ClickException(
                f"Could not follow the logs of agent '{name}': {exc}"
            ) from exc
        return

    try:
        text = agent.read_logs(
            component=component,
            tail=tail,
            source=source,
            since=since,
            until=until,
            previous=previous,
        )
    except Exception as exc:  # noqa: BLE001
        raise click.ClickException(
            f"Could not read the logs of agent '{name}': {exc}"
        ) from exc
    if output.JSON_MODE:
        output.print_json({"component": component, "logs": text})
        return
    if not text and not previous:
        click.echo(
            "<no logs> (a restarted container starts empty: --previous reads the last one)"
        )
        return
    click.echo(text or "<no logs>")


@agent_group.command("delete")
@click.argument("name")
@click.option("--yes", is_flag=True, help="Skip confirmation prompt.")
@click.option("--force", is_flag=True, help="Force-delete even when running.")
@click.pass_context
def agent_delete(ctx: click.Context, name: str, yes: bool, force: bool) -> None:
    """Delete an agent deployment.

    \f
    Args:
        ctx: Click context.
        name: Agent name.
        yes: Skip confirmation when True.
        force: Pass `force=True` to the SDK (stops the agent first if running).
    """
    agent = _get_agent(ctx, name)
    if not yes:
        output.confirm(f"Delete agent '{name}'?")
    try:
        agent.delete(force=force)
    except Exception as exc:  # noqa: BLE001
        raise click.ClickException(f"Could not delete agent '{name}': {exc}") from exc
    output.success("✓ Deleted agent %s", name)


def _show_warnings(caught: list[warnings.WarningMessage], skip: str | None) -> None:
    """Show the warnings caught around an SDK call, except the one whose text is ``skip``."""
    for w in caught:
        if str(w.message) != skip:
            warnings.showwarning(w.message, w.category, w.filename, w.lineno)


# USD per million tokens (input, output), as of _PRICES_AS_OF.
_PRICES_AS_OF = "2026-11-04"
_PRICES = {
    "claude-sonnet-5-5": (2.00, 10.00),
    "claude-sonnet-4-5": (3.00, 15.00),
}
_SUPPORTED_PROVIDERS = ("anthropic",)
_DEFAULT_MODEL = "anthropic/claude-sonnet-5-5"
_OWN_KEY = "Pass --key-secret <secret> to call the provider with your own key."
_AGENT_NAME = re.compile(r"[A-Za-z][A-Za-z0-9]*")
_PY_CASTS = {
    "int": "int",
    "bigint": "int",
    "smallint": "int",
    "tinyint": "int",
    "float": "float",
    "double": "float",
    "decimal": "float",
}


@agent_group.command("init")
@click.argument("name")
@click.option(
    "--reads",
    "reads",
    multiple=True,
    required=True,
    metavar="FG[:VERSION]",
    help="A feature group the agent answers from; repeat it or comma-separate. "
    "The latest version when none is given.",
)
@click.option(
    "--search",
    "search",
    metavar="FG[:VERSION]",
    help="An embedding feature group for a search tool (up to 10 neighbours).",
)
@click.option(
    "--model",
    help="The LLM, anthropic/claude-sonnet-5-5 by default: anthropic/<model>, or through "
    "the gateway one of its External models or `default`.",
)
@click.option(
    "--key-secret",
    help="Call the provider with your own key, held in this Hopsworks secret, instead "
    "of the project's LLM gateway. Check it with `hops secrets list`.",
)
@click.option(
    "--force", is_flag=True, help="Overwrite agents/NAME/agent.py if it exists."
)
@click.pass_context
def agent_init(
    ctx: click.Context,
    name: str,
    reads: tuple[str, ...],
    search: str | None,
    model: str | None,
    key_secret: str | None,
    force: bool,
) -> None:
    """Write agents/NAME/agent.py: a traced agent over feature groups.

    The script is an `AgentApp` that calls the LLM with tools: per feature
    group a bounded Trino aggregate (50 rows at most) and, when the group has
    a primary key and an online store, a primary-key lookup. The system prompt
    names the groups and their columns. Edit the prompt and tools, then deploy
    with the hint printed at the end. Nothing is deployed here.

    The agent calls the model through the project's LLM gateway, with the
    project's API key Hopsworks sets in the deployment: no provider key. Init
    refuses when `hops llm gateway status` does not show `Access: on`, and says
    why. With --key-secret it calls the provider with the key in that secret.

    \f
    Args:
        ctx: Click context.
        name: Agent name: a letter first, then letters and digits.
        reads: Feature groups, `name` or `name:version`.
        search: An embedding feature group, `name` or `name:version`.
        model: `provider/model`, or a gateway model name.
        key_secret: Secret name holding the user's own provider key.
        force: Overwrite an existing script.
    """
    if not _AGENT_NAME.fullmatch(name):
        raise click.BadParameter(
            "Use a letter first, then letters and digits.", param_hint="NAME"
        )
    model = model or _DEFAULT_MODEL
    target = Path("agents") / name / "agent.py"
    if target.exists() and not force:
        raise click.ClickException(
            f"{target} already exists. Pass --force to overwrite it."
        )
    gateway = False
    if key_secret:
        provider, _, model_name = model.partition("/")
        if provider not in _SUPPORTED_PROVIDERS or not model_name:
            raise click.BadParameter(
                f"Use anthropic/<model>; got '{model}'.", param_hint="--model"
            )
    else:
        model_name = _gateway_model(ctx, model)
        gateway = True

    from hopsworks.cli.commands import fg as fg_commands  # noqa: PLC0415

    groups = [
        _read_group(ctx, fg_commands, ref, search=False) for ref in _split_refs(reads)
    ]
    search_group = None
    if search:
        if importlib.util.find_spec("hopsworks_agents.embed") is None:
            raise click.ClickException(
                "Search needs the embedding endpoint (hopsworks_agents.embed), "
                "which this install does not have. Run without --search."
            )
        search_group = _read_group(ctx, fg_commands, search, search=True)

    code = _render_agent(
        name, model_name, key_secret, gateway, groups, search_group
    )
    ast.parse(code)
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(code, encoding="utf-8")

    tools = [t["name"] for t in _tool_specs(groups, search_group)]
    if output.JSON_MODE:
        output.print_json(
            {
                "path": str(target),
                "tools": tools,
                "model": model_name if gateway else model,
                "llm": "gateway" if gateway else "secret",
            }
        )
        return
    output.success("✓ Wrote %s", target)
    click.echo("Tools: " + ", ".join(tools))
    if gateway:
        click.echo(f"LLM: {model_name} through the project's LLM gateway")
    else:
        click.echo(f"LLM: {model} with the key in secret {key_secret}")
    click.echo(_deploy_hint(name, target, model_name, search_group))


def _gateway_model(ctx: click.Context, model: str) -> str:
    """The gateway's name for `model`, once the project's LLM gateway is on with an Anthropic base URL.

    The URL is not returned: the agent reads the one Hopsworks sets in its workload.
    """
    from hopsworks.cli.commands import llm  # noqa: PLC0415

    try:
        state = llm._gateway_state(llm._login(ctx))
    except click.ClickException as exc:
        # from None: the message already says why, and main would swap it for the cause's.
        raise click.ClickException(f"{exc.message} {_OWN_KEY}") from None
    if state["access"] != "on":
        why = state["message"] or (
            "Hopsworks could not read it; run `hops llm gateway status` again."
        )
        raise click.ClickException(
            f"The project's LLM gateway access is {state['access']}: {why} {_OWN_KEY}"
        )
    if not state["baseUrls"]["anthropic"]:
        raise click.ClickException(
            f"The project's LLM gateway shows no Anthropic base URL. {_OWN_KEY}"
        )
    names = state["externalModels"]
    choices = names + (["default"] if state["defaultRoutable"] else [])
    if model in choices:
        return model
    provider, _, bare = model.partition("/")
    matches = [
        n
        for n in names
        if n.partition("/")[2] == bare and n.partition("/")[0].endswith(provider)
    ]
    if len(matches) == 1:
        return matches[0]
    raise click.BadParameter(
        f"The project's LLM gateway has no model '{model}'. Pass one of: "
        f"{', '.join(choices) or 'none'}. {_OWN_KEY}",
        param_hint="--model",
    )


def _split_refs(values: tuple[str, ...]) -> list[str]:
    return [r.strip() for v in values for r in v.split(",") if r.strip()]


def _read_group(ctx: click.Context, fg_commands: Any, ref: str, search: bool) -> dict:
    """What the script needs of one feature group, read with the SDK."""
    fg_name, _, raw_version = ref.partition(":")
    try:
        version = int(raw_version) if raw_version else None
    except ValueError:
        raise click.BadParameter(
            f"Version of '{fg_name}' must be a number.", param_hint="--reads"
        ) from None
    fg = fg_commands._get_fg(ctx, fg_name, version)
    own_id = session.get_feature_store(ctx).id
    if getattr(fg, "feature_store_id", own_id) != own_id:
        raise click.ClickException(
            f"Feature group '{fg.name}' is in the shared feature store "
            f"'{getattr(fg, 'feature_store_name', None) or fg.feature_store_id}', "
            "not this project's own. An agent reads its own store only: "
            "copy the group into this project first."
        )
    features = getattr(fg, "features", []) or []
    group = {
        "name": fg.name,
        "version": fg.version,
        "description": output.first_line(getattr(fg, "description", ""), ""),
        "columns": [(f.name, f.type) for f in features],
        "primary_key": list(getattr(fg, "primary_key", []) or []),
        "online": bool(getattr(fg, "online_enabled", False)),
        "external": fg_commands._fg_type_label(fg) == "external",
        "sample": None,
        "embeddings": [],
    }
    if search:
        index = getattr(fg, "embedding_index", None)
        if index is None:
            raise click.ClickException(
                f"Feature group '{fg.name}' has no embedding index: pass an embedding group to --search."
            )
        group["embeddings"] = [e.name for e in index.get_embeddings()]
        return group
    if group["external"]:
        group["ingest"] = fg_commands._ingest_command(fg)
        try:
            rows = fg.read(dataframe_type="pandas", limit=_EXTERNAL_ROWS + 1)
        except Exception as exc:  # noqa: BLE001 - the generated tool reads the same way
            raise click.ClickException(
                f"Could not read the external feature group '{fg.name}': {exc}"
            ) from exc
        if len(rows) > _EXTERNAL_ROWS:
            raise click.ClickException(
                f"{fg.name} v{fg.version} has more than {_EXTERNAL_ROWS:,} rows and is an "
                "external feature group: an agent cannot load it per question. Copy it "
                f"into a table first: `{group['ingest']}`, then pass the ingested group "
                "to --reads."
            )
        group["sample"] = rows.head(3).to_dict(orient="records")
        return group
    try:
        rows = fg.select_all().show(3)
        group["sample"] = rows.head(3).to_dict(orient="records")
    except Exception as exc:  # noqa: BLE001 - a preview is a convenience, not a gate
        output.warn(
            "Could not preview %s: %s. Its suggested prompts are generic.", fg.name, exc
        )
    return group


def _table(group: dict) -> str:
    return f"{group['name']}_{group['version']}"


def _tool_specs(groups: list[dict], search_group: dict | None) -> list[dict]:
    """The Anthropic tool definitions, in the order the script lists them."""
    specs = []
    for g in groups:
        if g["external"]:
            specs.append(_external_spec(g))
            continue
        specs.append(
            {
                "name": f"aggregate_{g['name']}",
                "description": f"Run one Trino SELECT on {_table(g)} for counts, sums, "
                f"averages or top-k. At most {_MAX_ROWS} rows come back.",
                "input_schema": {
                    "type": "object",
                    "properties": {
                        "sql": {
                            "type": "string",
                            "description": f"A SELECT reading {_table(g)}, Trino dialect.",
                        }
                    },
                    "required": ["sql"],
                },
            }
        )
        if _has_lookup(g):
            specs.append(
                {
                    "name": f"lookup_{g['name']}",
                    "description": f"Read the rows of {g['name']} for one primary key, "
                    "from the online store.",
                    "input_schema": {
                        "type": "object",
                        "properties": {
                            pk: {"type": "string", "description": f"Value of {pk}."}
                            for pk in g["primary_key"]
                        },
                        "required": g["primary_key"],
                    },
                }
            )
    if search_group:
        specs.append(
            {
                "name": "search",
                "description": f"Find the rows of {search_group['name']} closest in "
                "meaning to a text query.",
                "input_schema": {
                    "type": "object",
                    "properties": {
                        "query": {"type": "string"},
                        "k": {
                            "type": "integer",
                            "description": "Rows to return, 1 to 10.",
                        },
                    },
                    "required": ["query"],
                },
            }
        )
    return specs


def _external_spec(group: dict) -> dict:
    """The tool over an external feature group: a structured read, since it has no SQL table."""
    names = [c for c, _ in group["columns"]]
    column = {"type": "string", "enum": names}
    return {
        "name": f"aggregate_{group['name']}",
        "description": f"Read {_table(group)}, an external feature group, for rows, "
        "counts, sums, averages or top-k. Filters, grouping and metrics are applied to "
        "the rows read from the group through the Hopsworks Query Service, all of "
        f"them, so the numbers are exact: a group past {_EXTERNAL_ROWS:,} rows is "
        f"refused, never truncated. The rows were read at most 10 minutes ago. At most "
        f"{_MAX_ROWS} rows come back. Columns: "
        + ", ".join(f"{c} ({t})" for c, t in group["columns"])
        + ".",
        "input_schema": {
            "type": "object",
            "properties": {
                "columns": {
                    "type": "array",
                    "items": column,
                    "description": "Columns of the rows to return; all when left out. "
                    "Not used with group_by or metrics.",
                },
                "filters": {
                    "type": "array",
                    "description": "Conditions a row must meet, all of them (AND).",
                    "items": {
                        "type": "object",
                        "properties": {
                            "column": column,
                            "op": {"type": "string", "enum": _EXTERNAL_OPS},
                            "value": {
                                "description": "The value to compare with; a list "
                                "of values for `in`."
                            },
                        },
                        "required": ["column", "op", "value"],
                    },
                },
                "group_by": {
                    "type": "array",
                    "items": column,
                    "description": "Columns to group the rows by.",
                },
                "metrics": {
                    "type": "array",
                    "description": "One value per group, or over all rows without "
                    "group_by, returned as <fn>_<column>. `count` with no column "
                    "counts rows, returned as `count`.",
                    "items": {
                        "type": "object",
                        "properties": {
                            "column": column,
                            "fn": {"type": "string", "enum": _EXTERNAL_METRICS},
                        },
                        "required": ["fn"],
                    },
                },
                "order_by": {
                    "type": "array",
                    "description": "Sort keys, first one first: a returned column "
                    "or metric name.",
                    "items": {
                        "type": "object",
                        "properties": {
                            "column": {"type": "string"},
                            "descending": {"type": "boolean"},
                        },
                        "required": ["column"],
                    },
                },
                "limit": {
                    "type": "integer",
                    "description": f"Rows to return, 1 to {_MAX_ROWS}.",
                },
            },
        },
    }


_MAX_ROWS = 50

# The most rows of an external feature group an agent reads to answer from.
_EXTERNAL_ROWS = 100_000

# What the external group tool accepts: the keys of OPS and METRICS in agent_init_rows.py.tmpl.
_EXTERNAL_OPS = ["==", "!=", ">", ">=", "<", "<=", "in"]
_EXTERNAL_METRICS = ["count", "sum", "avg", "min", "max", "count_distinct"]


def _has_lookup(group: dict) -> bool:
    return bool(group["online"] and group["primary_key"])


# The generated agent's gateway check. Hopsworks sets both variables in the project's
# deployments, jobs, apps and Jupyter while its LLM gateway is on; the URL is a cluster
# address, so the script never carries one of its own.
GATEWAY_SETTINGS = """\
# The project's LLM gateway URL and API key, which Hopsworks sets in the workload.
_missing = [
    v for v in ("HOPSWORKS_LLM_ANTHROPIC_BASE_URL", "SERVING_API_KEY") if not os.environ.get(v)
]
if _missing:
    raise RuntimeError(
        f"{' and '.join(_missing)} not set. Hopsworks sets the LLM gateway variables in "
        "the project's deployments, jobs, apps and Jupyter while its access is on: "
        "see `hops llm gateway status`."
    )"""


def _render_agent(
    name: str,
    model_name: str,
    key_secret: str | None,
    gateway: bool,
    groups: list[dict],
    search_group: dict | None,
) -> str:
    from hopsworks.cli import scaffold  # noqa: PLC0415

    template = scaffold.load_template("agent_init.py.tmpl")
    tool_code, imports = "", ""
    if any(g["external"] for g in groups):
        imports = "import threading\nimport time\n\nimport pandas as pd\n"
        tool_code = _fill(
            scaffold.load_template("agent_init_rows.py.tmpl"),
            BOUND=str(_EXTERNAL_ROWS),
        )
    for g in groups:
        types = dict(g["columns"])
        casts = {
            pk: _PY_CASTS.get(str(types.get(pk, "")).split("(")[0].lower(), "str")
            for pk in g["primary_key"]
        }
        lookup = ""
        if _has_lookup(g):
            lookup = _fill(
                scaffold.load_template("agent_init_lookup.py.tmpl"),
                FN=g["name"],
                CASTS="{"
                + ", ".join(f"{json.dumps(k)}: {v}" for k, v in casts.items())
                + "}",
            )
        tool_code += _fill(
            scaffold.load_template(
                "agent_init_external.py.tmpl"
                if g["external"]
                else "agent_init_group.py.tmpl"
            ),
            FN=g["name"],
            FG=json.dumps(g["name"]),
            VERSION=str(g["version"]),
            TABLE=json.dumps(_table(g)),
            INGEST=json.dumps(g.get("ingest", "")),
            LOOKUP=lookup,
        )
    if search_group:
        imports += "from hopsworks_agents.embed import embed_query\n"
        tool_code += _fill(
            scaffold.load_template("agent_init_search.py.tmpl"),
            FG=json.dumps(search_group["name"]),
            VERSION=str(search_group["version"]),
            SKIP=json.dumps(search_group["embeddings"]),
        )
    specs = _tool_specs(groups, search_group)
    handler_map = (
        "{\n" + "".join(f'    "{s["name"]}": {s["name"]},\n' for s in specs) + "}"
    )
    return _fill(
        template,
        NAME=json.dumps(name),
        NAME_TEXT=name,
        TABLES=", ".join(_table(g) for g in groups),
        IMPORTS=imports,
        PRICE_COMMENT=_price_comment(model_name),
        MODEL=json.dumps(model_name),
        LLM_SETTINGS=(
            GATEWAY_SETTINGS if gateway else f"KEY_SECRET = {json.dumps(key_secret)}"
        ),
        LLM_CLIENT=(
            "client = Anthropic(\n"
            '    base_url=os.environ["HOPSWORKS_LLM_ANTHROPIC_BASE_URL"],\n'
            '    api_key=os.environ["SERVING_API_KEY"],\n'
            ")"
            if gateway
            else "client = Anthropic(api_key=hopsworks.get_secrets_api().get(KEY_SECRET))"
        ),
        SYSTEM_PROMPT=_system_prompt(name, groups, search_group),
        DESCRIPTION=json.dumps(
            f"Answers questions about {', '.join(g['name'] for g in groups)}."
        ),
        PROMPTS="[\n"
        + "".join(f"        {json.dumps(p)},\n" for p in _suggested_prompts(groups))
        + "    ]",
        TOOL_CODE=tool_code,
        TOOL_SCHEMAS=json.dumps(specs, indent=4),
        TOOL_HANDLERS=handler_map,
    )


def _fill(template: str, **values: str) -> str:
    for key, value in values.items():
        template = template.replace(f"@@{key}@@", value)
    return re.sub(r"\n{4,}", "\n\n\n", template)


# A description that names a source path or a test fixture was written for developers, not for
# the agent's users: the prompt then names the table only.
_NOT_PROSE = re.compile(
    r"\bfixtures?\b|[\w.-]+/[\w.-]+/|\b[\w-]+\.(?:py|ts|tsx|js|mjs|json|ya?ml|sql|ipynb)\b",
    re.IGNORECASE,
)


def _prose(description: str) -> str:
    return "" if _NOT_PROSE.search(description or "") else description


def _system_prompt(name: str, groups: list[dict], search_group: dict | None) -> str:
    lines = [
        f"You are {name}, an assistant that answers questions about the tables below.",
        "Answer with numbers from tool results only, and say so when the data has none.",
        f"Every tool returns at most {_MAX_ROWS} rows: aggregate "
        + ("in the tool call" if any(g["external"] for g in groups) else "in SQL")
        + " instead of listing.",
        "",
    ]
    for g in groups:
        lines.append(
            f"Table {_table(g)} (feature group {g['name']}, version {g['version']})"
            + (f": {_prose(g['description'])}" if _prose(g["description"]) else "")
        )
        if g["primary_key"]:
            lines.append(f"  primary key: {', '.join(g['primary_key'])}")
        lines.append(f"  columns: {', '.join(f'{c} ({t})' for c, t in g['columns'])}")
        if g["external"]:
            lines.append(
                f"  aggregate_{g['name']} takes columns, filters, group_by, metrics, "
                "order_by and limit, not SQL"
            )
    if search_group:
        lines.append(
            f"Search tool: meaning-based lookup in {search_group['name']}; "
            "cite what it returns. When it answers that search is unavailable, "
            "say so in your answer and answer without it."
        )
    body = "".join(f"        {json.dumps(line)},\n" for line in lines)
    return '"\\n".join(\n    [\n' + body + "    ]\n)"


def _suggested_prompts(groups: list[dict]) -> list[str]:
    first = groups[0]
    prompts = [f"How many rows does {first['name']} have?"]
    sample = (first["sample"] or [None])[0]
    pk = first["primary_key"][0] if first["primary_key"] else None
    if sample and pk and _has_lookup(first):
        prompts.append(f"What do we know about {pk} {sample[pk]}?")
    other = next(
        (c for c, _ in first["columns"] if c not in first["primary_key"]), None
    )
    if other:
        prompts.append(f"What are the most common values of {other}?")
    return prompts


def _price(model_name: str) -> tuple[float, float] | None:
    """The list price of a model, a gateway name such as `hopsable-anthropic/<model>` by its model."""
    return _PRICES.get(model_name) or _PRICES.get(model_name.partition("/")[2])


def _price_comment(model_name: str) -> str:
    price = _price(model_name)
    if price:
        return (
            f"# Prices, USD per million tokens, as of {_PRICES_AS_OF}: "
            f"{model_name} input {price[0]:.2f}, output {price[1]:.2f}\n"
        )
    return (
        f"# Prices for {model_name} are not in the CLI's table: take them from "
        "the provider before deploying.\n"
    )


def _deploy_hint(
    name: str, target: Path, model_name: str, search_group: dict | None = None
) -> str:
    # `hops fg embed delete` refuses while a deployment's description names its group.
    description = ""
    if search_group:
        from hopsworks.cli import embed_run  # noqa: PLC0415

        description = (
            f'      description="Searches {search_group["name"]}. '
            f'{embed_run.SEARCH}{search_group["name"]}",\n'
        )
        # The search tool embeds each query; its pod reads the embedding settings from its environment.
        from hopsworks_agents import embed as embed_client  # noqa: PLC0415

        settings = {
            k: os.environ[k]
            for k in (embed_client.PROJECT_ENV, embed_client.MODEL_ENV)
            if os.environ.get(k)
        }
        if settings:
            description += f"      env_vars={json.dumps(settings)},\n"
    price = _price(model_name)
    tracing = '{"enabled": True'
    if price:
        tracing += (
            f', "input_token_price_per_million_tokens": {price[0]}'
            f', "output_token_price_per_million_tokens": {price[1]}'
        )
    else:
        tracing += ', "input_token_price_per_million_tokens": <in>, "output_token_price_per_million_tokens": <out>'
    tracing += "}"
    return (
        f"Edit the system prompt and tools, then deploy with tracing and prices "
        f"(prices for {model_name} as of {_PRICES_AS_OF}):\n"
        "  project = hopsworks.login()\n"
        "  agent = project.get_agent_serving().deploy_agent(\n"
        f'      entry="{target}", name="{name}", environment="python-agent-pipeline",\n'
        f"{description}"
        f"      tracing={tracing})\n"
        "  agent.start(await_running=900)"
    )


def _get_model_serving(ctx: click.Context) -> Any:
    project = session.get_project(ctx)
    return project.get_model_serving()


def _chat_protocol(agent: Any) -> str | None:
    """The protocol of the agent's stored chat contract, if it has one."""
    config = _predictor_attr(agent, "chat_config", None)
    return config.get("protocol") if isinstance(config, dict) else None


def _memory_limit(memory: int | None) -> Any:
    """The predictor resources with this memory limit, the rest at their defaults."""
    if memory is None:
        return None
    from hsml.resources import PredictorResources, Resources

    return PredictorResources(limits=Resources(cores=None, memory=memory, gpus=None))


def _get_agent(ctx: click.Context, name: str) -> Any:
    ms = _get_model_serving(ctx)
    try:
        d = ms.get_deployment(name)
    except Exception as exc:  # noqa: BLE001
        raise click.ClickException(f"Could not find agent '{name}': {exc}") from exc
    if d is None or not _is_agent(d):
        raise click.ClickException(f"Agent '{name}' not found.")
    return d


def _is_agent(d: Any) -> bool:
    """Identify server-only (agent) deployments with no attached model.

    Prefer the SDK-provided ``has_model`` attribute when available because it
    accounts for the full deployment model attachment state.
    Fall back to the legacy ``model_name`` heuristic for non-SDK objects.
    """
    if getattr(d, "has_feature_view", False) is True:
        return False
    has_model = getattr(d, "has_model", None)
    if has_model is not None:
        return not bool(has_model)
    return getattr(d, "model_name", None) in (None, "")


LLM_SOURCES = ("PROJECT", "SHARED", "EXTERNAL")


def _llm_pick(value: str | None) -> dict[str, str] | None:
    """`--llm` as the SDK's pick: `default`, or `SOURCE:ID` split at the first colon."""
    if value is None:
        return None
    if value.strip().lower() == "default":
        return {"source": "DEFAULT"}
    source, colon, model_id = value.partition(":")
    if not colon or source.strip().upper() not in LLM_SOURCES or not model_id.strip():
        raise click.BadParameter(
            f"default, or SOURCE:ID with SOURCE one of {', '.join(LLM_SOURCES)}",
            param_hint="--llm",
        )
    return {"source": source.strip().upper(), "id": model_id.strip()}


def _llm_label(pick: Any) -> str:
    if not isinstance(pick, dict) or not pick.get("source"):
        return "project default"
    return f"{pick['source']}:{pick.get('id', '')}"


def _predictor_attr(d: Any, attr: str, default: Any) -> Any:
    predictor = getattr(d, "predictor", None)
    return getattr(predictor, attr, default) if predictor is not None else default


def _deployment_status(d: Any) -> str:
    """Whether the agent is running, which has to be asked for rather than read.

    A deployment's state is not an attribute on the object: `get_state()` fetches
    it. Reading `status`/`deployment_state`/`_state` off a deployment that had not
    been asked found nothing every time, so `hops agent info` printed `Status -`
    for a pod that was running and answering -- the one line anybody runs the
    command for. The attributes stay as a fallback for an object that carries one.
    """
    try:
        state = d.get_state()
    except Exception:  # noqa: BLE001 -- a status we cannot fetch is not a failed command
        state = None
    status = getattr(state, "status", None)
    if status:
        return str(status)
    for attr in ("status", "deployment_state", "_state"):
        value = getattr(d, attr, None)
        if value:
            return str(value)
    return "-"


def _git_rows(d: Any) -> list[list[Any]]:
    """Git source rows, omitted entirely for an agent deployed from a project file."""
    git_url = _predictor_attr(d, "git_url", None)
    if not git_url:
        return []
    # Branch is optional: with none configured the clone takes the repository's default, and the
    # running deployment reports the name it resolved to.
    branch = _predictor_attr(d, "git_branch", None) or _predictor_attr(
        d, "git_resolved_branch", None
    )
    return [
        ["Git URL", git_url],
        ["Git provider", _predictor_attr(d, "git_provider", None) or "-"],
        ["Git branch", branch or "default branch"],
        [
            "Auto-redeploy",
            "Enabled" if _predictor_attr(d, "git_auto_redeploy", False) else "Disabled",
        ],
        ["Deployed commit", _predictor_attr(d, "git_current_commit", None) or "-"],
    ]


def _agent_to_dict(d: Any) -> dict[str, Any]:
    return {
        "git_url": _predictor_attr(d, "git_url", None),
        "git_provider": _predictor_attr(d, "git_provider", None),
        "git_branch": _predictor_attr(d, "git_branch", None),
        "git_resolved_branch": _predictor_attr(d, "git_resolved_branch", None),
        "git_auto_redeploy": bool(_predictor_attr(d, "git_auto_redeploy", False)),
        "git_current_commit": _predictor_attr(d, "git_current_commit", None),
        "id": getattr(d, "id", None),
        "name": getattr(d, "name", None),
        "environment": _predictor_attr(d, "environment", None),
        "script_file": _predictor_attr(d, "script_file", None),
        "serving_tool": getattr(d, "serving_tool", None),
        "model_server": getattr(d, "model_server", None),
        "api_protocol": getattr(d, "api_protocol", None),
        "agent_framework": _predictor_attr(d, "agent_framework", None),
        "chat_config": _predictor_attr(d, "chat_config", None),
        "a2a_public_card": _predictor_attr(d, "a2a_public_card", None),
        "llm": _predictor_attr(d, "llm", None),
        "description": getattr(d, "description", None),
        "status": _deployment_status(d),
    }
