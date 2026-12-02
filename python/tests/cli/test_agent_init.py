"""``hops agent init`` writes a script that parses, with the spans and bounds the playbook names."""

from __future__ import annotations

import ast
import py_compile
import runpy
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

import pandas as pd
import pytest
from click.testing import CliRunner
from hopsworks.cli.main import cli


def _fg(name, columns, primary_key, online=True, version=1, store_id=67):
    fg = mock.MagicMock()
    fg.name, fg.version = name, version
    fg.feature_store_id = store_id
    fg.feature_store_name = (
        "demo_featurestore" if store_id == 67 else "other_featurestore"
    )
    fg.description = ""
    fg.features = [SimpleNamespace(name=n, type=t) for n, t in columns]
    fg.primary_key = primary_key
    fg.online_enabled = online
    fg.select_all.return_value.show.return_value = pd.DataFrame(
        {n: [1, 2, 3] for n, _ in columns}
    )
    return fg


@pytest.fixture
def contacts(mock_project):
    fg = _fg("contacts", [("id", "bigint"), ("email", "string")], ["id"])
    mock_project.get_feature_store.return_value.get_feature_group.return_value = fg
    return fg


@pytest.fixture(autouse=True)
def in_tmp(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)


_ANTHROPIC_URL = "https://gw.example/v1/demo/v1/anthropic"


def _gateway(blocked=False, reason=None, routable=False):
    """The GET of the project's LLM gateway, as hopsworks-ee answers it."""
    return {
        "enabled": True,
        "available": True,
        "externalAccess": {"blocked": blocked, "reason": reason},
        "ownerEnabled": True,
        "baseUrls": {
            "openai": "https://gw.example/v1/demo/v1",
            "anthropic": _ANTHROPIC_URL,
        },
        "externalModels": [
            {"name": "hopsable-anthropic/claude-sonnet-5-5"},
            {"name": "hopsable-anthropic/claude-haiku-5-5"},
        ],
        "defaultModel": {"source": "hopsable", "id": "claude-sonnet-5-5"},
        "defaultRoutable": routable,
    }


@pytest.fixture(autouse=True)
def rest(mock_project, monkeypatch):
    """The Hopsworks REST client: the project's LLM gateway with access on."""
    from hopsworks_common import client

    rest = mock.MagicMock(_project_id=119)
    rest._send_request.return_value = _gateway()
    monkeypatch.setattr(client, "_get_instance", lambda: rest)
    return rest


def _init(tmp_path, *args):
    result = CliRunner().invoke(cli, ["agent", "init", *args])
    path = tmp_path / "agents" / args[0] / "agent.py"
    return result, path.read_text() if path.exists() else None


def test_init_writes_a_script_that_parses(contacts, tmp_path):
    result, code = _init(tmp_path, "bot1", "--reads", "contacts")
    assert result.exit_code == 0, result.output
    ast.parse(code)
    assert 'framework="custom"' in code
    assert "tool_events=True" in code
    assert "aggregate_contacts" in code and "lookup_contacts" in code
    assert "LIMIT {MAX_ROWS}" in code and "MAX_ROWS = 50" in code
    assert '"openinference.span.kind": "TOOL"' in code
    assert code.count("llm.token_count.prompt") == 1
    assert "asyncio.to_thread" in code
    assert 'if __name__ == "__main__":' in code
    assert "claude-sonnet-5-5 input 2.00, output 10.00" in code
    assert "contacts_1" in code and "email (string)" in code
    assert "input_token_price_per_million_tokens" in result.output


def test_init_reads_the_key_from_the_secret_and_never_names_a_value(contacts, tmp_path):
    result, code = _init(
        tmp_path, "bot1", "--reads", "contacts", "--key-secret", "mykey"
    )
    assert result.exit_code == 0, result.output
    assert 'KEY_SECRET = "mykey"' in code
    assert "get_secrets_api().get(KEY_SECRET)" in code
    assert "print(" not in code


def test_init_refuses_to_overwrite_without_force(contacts):
    runner = CliRunner()
    base = ["agent", "init", "bot1", "--reads", "contacts"]
    assert runner.invoke(cli, base).exit_code == 0
    again = runner.invoke(cli, base)
    assert again.exit_code == 1
    assert "already exists. Pass --force" in again.output
    assert runner.invoke(cli, [*base, "--force"]).exit_code == 0


def test_init_without_an_online_store_has_no_lookup(mock_project, tmp_path):
    fg = _fg("events", [("id", "bigint")], ["id"], online=False)
    mock_project.get_feature_store.return_value.get_feature_group.return_value = fg
    result, code = _init(tmp_path, "bot1", "--reads", "events")
    assert result.exit_code == 0, result.output
    assert "aggregate_events" in code and "lookup_events" not in code


def test_init_an_unreadable_preview_still_writes_the_script(mock_project, tmp_path):
    fg = _fg("events", [("id", "bigint")], ["id"])
    fg.select_all.return_value.show.side_effect = RuntimeError("no commits")
    mock_project.get_feature_store.return_value.get_feature_group.return_value = fg
    result, code = _init(tmp_path, "bot1", "--reads", "events")
    assert result.exit_code == 0, result.output
    ast.parse(code)


def test_init_search_without_the_embedding_module_is_refused(contacts, tmp_path):
    with mock.patch("importlib.util.find_spec", return_value=None):
        result, code = _init(
            tmp_path, "bot1", "--reads", "contacts", "--search", "contacts"
        )
    assert result.exit_code == 1
    assert "Search needs the embedding endpoint" in result.output
    assert code is None


def test_init_schema_is_the_feature_store_name(contacts, tmp_path):
    result, code = _init(tmp_path, "bot1", "--reads", "contacts")
    assert result.exit_code == 0, result.output
    assert "SCHEMA = fs.name.lower()" in code
    assert "backing_name" not in code


def test_init_search_with_the_embedding_module(mock_project, tmp_path):
    docs = _fg("docs", [("id", "bigint"), ("vec", "array<float>")], ["id"])
    docs.embedding_index.get_embeddings.return_value = [SimpleNamespace(name="vec")]
    mock_project.get_feature_store.return_value.get_feature_group.return_value = docs
    with mock.patch("importlib.util.find_spec", return_value=object()):
        result, code = _init(tmp_path, "bot1", "--reads", "docs", "--search", "docs")
    assert result.exit_code == 0, result.output
    ast.parse(code)
    assert "from hopsworks_agents.embed import embed_query" in code
    assert "min(int(k), 10)" in code
    assert 'SEARCH_SKIP = ["vec"]' in code
    assert "search_unavailable" in code
    assert "say so in your answer and answer without it" in code


@pytest.mark.parametrize(
    ("args", "message"),
    [
        (["1bot", "--reads", "contacts"], "letter first"),
        (
            [
                "bot1",
                "--reads",
                "contacts",
                "--model",
                "openai/gpt",
                "--key-secret",
                "k",
            ],
            "anthropic/<model>",
        ),
        (
            ["bot1", "--reads", "contacts", "--model", "openai/gpt"],
            "has no model 'openai/gpt'. Pass one of: hopsable-anthropic/claude-sonnet-5-5",
        ),
    ],
)
def test_init_rejects_bad_input(contacts, tmp_path, args, message):
    result, code = _init(tmp_path, *args)
    assert result.exit_code == 2
    assert message in result.output
    assert code is None


def test_lookup_filters_through_get_feature():
    # Attribute access on a group returns its own `id`, `name` or `version` for such key columns.
    template = (
        Path(__file__).parents[2]
        / "hopsworks"
        / "cli"
        / "templates"
        / "agent_init.py.tmpl"
    ).read_text()
    assert "getattr(fg, column)" not in template
    assert "fg.get_feature(column) == cast(keys[column])" in template


def test_init_calls_the_project_gateway_by_default_with_no_provider_key(
    contacts, tmp_path, rest
):
    result, code = _init(tmp_path, "bot1", "--reads", "contacts")
    assert result.exit_code == 0, result.output
    ast.parse(code)
    rest._send_request.assert_called_once()
    assert rest._send_request.call_args.args[:2] == (
        "GET",
        ["project", 119, "serving", "llmGateway"],
    )
    assert (
        'GATEWAY_URL = os.environ.get("HOPSWORKS_LLM_ANTHROPIC_BASE_URL") or '
        f'"{_ANTHROPIC_URL}"' in code
    )
    assert (
        'client = Anthropic(base_url=GATEWAY_URL, api_key=os.environ["SERVING_API_KEY"])'
        in code
    )
    assert (
        'MODEL = os.environ.get("AGENT_MODEL", "hopsable-anthropic/claude-sonnet-5-5")'
        in code
    )
    assert "get_secrets_api" not in code and "KEY_SECRET" not in code
    assert "claude-sonnet-5-5 input 2.00, output 10.00" in code
    assert "through the project's LLM gateway" in result.output


def test_init_gateway_takes_a_gateway_model_name_and_default_when_it_routes(
    contacts, tmp_path, rest
):
    result, code = _init(
        tmp_path,
        "bot1",
        "--reads",
        "contacts",
        "--model",
        "hopsable-anthropic/claude-haiku-5-5",
    )
    assert result.exit_code == 0, result.output
    assert '"hopsable-anthropic/claude-haiku-5-5")' in code

    refused, _ = _init(tmp_path, "bot2", "--reads", "contacts", "--model", "default")
    assert refused.exit_code == 2
    assert "has no model 'default'" in refused.output

    rest._send_request.return_value = _gateway(routable=True)
    result, code = _init(tmp_path, "bot3", "--reads", "contacts", "--model", "default")
    assert result.exit_code == 0, result.output
    assert 'MODEL = os.environ.get("AGENT_MODEL", "default")' in code


def test_init_with_the_gateway_off_says_why_and_writes_nothing(
    contacts, tmp_path, rest
):
    rest._send_request.return_value = _gateway(blocked=True, reason="credit")
    result, code = _init(tmp_path, "bot1", "--reads", "contacts")
    assert result.exit_code == 1
    assert (
        "The project's LLM gateway access is off: The project's credit is used up."
        in result.output
    )
    assert "Pass --key-secret <secret>" in result.output
    assert code is None


def test_init_on_a_cluster_without_the_gateway_names_the_own_key_option(
    contacts, tmp_path, rest
):
    from hopsworks_common.client.exceptions import RestAPIError

    response = mock.MagicMock(status_code=404)
    response.json.return_value = {"errorCode": 120000, "usrMsg": "not found"}
    rest._send_request.side_effect = RestAPIError("url", response)
    result, code = _init(tmp_path, "bot1", "--reads", "contacts")
    assert result.exit_code == 1
    assert (
        "does not support LLM gateway access control. Pass --key-secret"
        in result.output
    )
    assert code is None


def test_init_with_key_secret_reads_the_own_key_and_never_asks_the_gateway(
    contacts, tmp_path, rest
):
    result, code = _init(
        tmp_path, "bot1", "--reads", "contacts", "--key-secret", "anthropic_api_key"
    )
    assert result.exit_code == 0, result.output
    rest._send_request.assert_not_called()
    assert 'KEY_SECRET = "anthropic_api_key"' in code
    assert (
        "client = Anthropic(api_key=hopsworks.get_secrets_api().get(KEY_SECRET))"
        in code
    )
    assert 'MODEL = os.environ.get("AGENT_MODEL", "claude-sonnet-5-5")' in code
    assert "GATEWAY_URL" not in code and "SERVING_API_KEY" not in code


def test_the_agent_playbooks_take_the_gateway_before_a_provider_key():
    templates = Path(__file__).parents[2] / "hopsworks" / "cli" / "templates"
    piece = (templates / "hops-piece-agent.md").read_text()
    step = piece[piece.index("3. **The LLM.**") : piece.index("4. **Edit.**")]
    assert step.index("`hops llm gateway status`") < step.index("Ask for a provider")
    assert "With `Access: on`" in step and "no key is asked" in step
    assert "llm: gateway | key" in piece
    builder = (templates / "hops-agent-builder.md").read_text()
    assert "[--key-secret <key_secret>]" in builder
    assert "`--key-secret` only for `llm: key`" in builder
    assert 'api_key_env="SERVING_API_KEY"' in builder
    for name in ("hops-semantic-layer.md", "hops.md"):
        text = (templates / name).read_text()
        assert "LLM gateway" in text and "its API key saved as a secret" not in text


def _external_fg(rows, name="traffic"):
    from hsfs.feature_group import ExternalFeatureGroup

    fg = mock.MagicMock(spec=ExternalFeatureGroup)
    fg.name, fg.version = name, 1
    fg.feature_store_id, fg.feature_store_name = 67, "demo_featurestore"
    fg.description = ""
    fg.features = [
        SimpleNamespace(name="id", type="bigint"),
        SimpleNamespace(name="source", type="string"),
    ]
    fg.primary_key = ["id"]
    fg.online_enabled = False
    fg.embedding_index = None
    fg.data_source = mock.MagicMock(table="ga_traffic")
    fg.data_source.storage_connector.name = "ga_sync"
    fg.read.return_value = _frame(rows)
    return fg


def _frame(rows):
    return pd.DataFrame({"id": range(rows), "source": ["ads", "mail"] * (rows // 2)})


@pytest.fixture
def traffic(mock_project):
    fg = _external_fg(120)
    mock_project.get_feature_store.return_value.get_feature_group.return_value = fg
    return fg


_INGEST = (
    "hops fg ingest <new name> --connector ga_sync --table ga_traffic "
    "--primary-key <key>"
)


def test_init_gives_an_external_group_a_duckdb_tool(traffic, tmp_path):
    result, code = _init(tmp_path, "bot1", "--reads", "traffic")
    assert result.exit_code == 0, result.output
    py_compile.compile(
        str(tmp_path / "agents" / "bot1" / "agent.py"),
        cfile=str(tmp_path / "agent.pyc"),
        doraise=True,
    )
    assert "Tools: aggregate_traffic\n" in result.output
    traffic.read.assert_called_once_with(dataframe_type="pandas", limit=100_001)
    assert "import duckdb" in code and "ROWS_BOUND = 100000" in code
    assert f'run_rows_sql(sql, "traffic_1", FG_traffic, "{_INGEST}")' in code
    assert "Run one DuckDB SELECT on the rows of traffic_1 for counts" in code
    assert "A SELECT reading traffic_1, DuckDB dialect." in code
    assert "aggregate_traffic runs DuckDB SQL on its rows, not Trino's dialect" in code
    assert "Trino SELECT" not in code and "lookup_traffic" not in code


def test_init_keeps_the_trino_tool_for_a_managed_group_beside_an_external_one(
    contacts, tmp_path, mock_project
):
    groups = {"contacts": contacts, "traffic": _external_fg(120)}
    fs = mock_project.get_feature_store.return_value
    fs.get_feature_group.side_effect = lambda name, *a, **k: groups[name]
    result, code = _init(tmp_path, "bot1", "--reads", "contacts,traffic")
    assert result.exit_code == 0, result.output
    assert "Tools: aggregate_contacts, lookup_contacts, aggregate_traffic\n" in (
        result.output
    )
    assert 'return run_sql(sql, "contacts_1")' in code
    assert "Run one Trino SELECT on contacts_1 for counts" in code
    assert "A SELECT reading contacts_1, Trino dialect." in code
    contacts.read.assert_not_called()


def test_init_writes_no_duckdb_code_for_managed_groups(contacts, tmp_path):
    result, code = _init(tmp_path, "bot1", "--reads", "contacts")
    assert result.exit_code == 0, result.output
    assert "duckdb" not in code.lower() and "import time" not in code
    contacts.read.assert_not_called()


def test_init_refuses_an_external_group_over_the_bound(traffic, tmp_path):
    traffic.read.return_value = _frame(100_002)
    result, code = _init(tmp_path, "bot1", "--reads", "traffic")
    assert result.exit_code == 1
    assert result.output.strip() == (
        "Error: traffic v1 has more than 100,000 rows and is an external feature "
        "group: an agent cannot load it per question. Copy it into a table first: "
        f"`{_INGEST}`, then pass the ingested group to --reads."
    )
    assert code is None


def test_init_refuses_an_external_group_it_cannot_read(traffic, tmp_path):
    traffic.read.side_effect = RuntimeError("source refused the login")
    result, code = _init(tmp_path, "bot1", "--reads", "traffic")
    assert result.exit_code == 1
    assert (
        "Could not read the external feature group 'traffic': source refused the login"
        in result.output
    )
    assert code is None


@pytest.fixture
def agent(traffic, tmp_path, mock_project, monkeypatch):
    """The script init wrote for the external group, run with the fake project behind its login."""
    result, _ = _init(tmp_path, "bot1", "--reads", "traffic")
    assert result.exit_code == 0, result.output
    monkeypatch.setenv("SERVING_API_KEY", "k")
    with mock.patch("hopsworks.login", return_value=mock_project):
        return runpy.run_path(str(tmp_path / "agents" / "bot1" / "agent.py"))


def test_the_duckdb_tool_answers_a_count_and_caps_its_rows(agent, traffic):
    aggregate = agent["HANDLERS"]["aggregate_traffic"]
    assert aggregate(sql="SELECT count(*) AS n FROM traffic_1;") == [{"n": 120}]
    by_source = aggregate(
        sql="SELECT source, count(*) AS n FROM traffic_1 GROUP BY source ORDER BY source"
    )
    assert by_source == [{"source": "ads", "n": 60}, {"source": "mail", "n": 60}]
    listed = aggregate(sql="SELECT id FROM traffic_1 ORDER BY id")
    assert len(listed) == 50 and listed[-1] == {"id": 49}


def test_the_duckdb_tool_reads_the_group_once_per_ten_minutes(agent, traffic):
    aggregate = agent["HANDLERS"]["aggregate_traffic"]
    clock = SimpleNamespace(now=1000.0)
    agent["run_rows_sql"].__globals__["time"] = SimpleNamespace(
        monotonic=lambda: clock.now
    )
    traffic.read.reset_mock()
    count = "SELECT count(*) AS n FROM traffic_1"
    assert aggregate(sql=count) == [{"n": 120}]
    traffic.read.return_value = _frame(40)
    clock.now += 599
    assert aggregate(sql=count) == [{"n": 120}]
    traffic.read.assert_called_once_with(dataframe_type="pandas", limit=100_001)
    clock.now += 2
    assert aggregate(sql=count) == [{"n": 40}]
    assert traffic.read.call_count == 2


def test_the_duckdb_tool_refuses_a_source_grown_past_the_bound(agent, traffic):
    aggregate = agent["HANDLERS"]["aggregate_traffic"]
    clock = SimpleNamespace(now=1000.0)
    agent["run_rows_sql"].__globals__["time"] = SimpleNamespace(
        monotonic=lambda: clock.now
    )
    count = "SELECT count(*) AS n FROM traffic_1"
    assert aggregate(sql=count) == [{"n": 120}]
    traffic.read.return_value = _frame(100_002)
    clock.now += 601
    traffic.read.reset_mock()
    for _ in range(2):
        with pytest.raises(ValueError, match="more than 100,000 rows") as refused:
            aggregate(sql=count)
        assert f"`{_INGEST}`" in str(refused.value)
    traffic.read.assert_called_once_with(dataframe_type="pandas", limit=100_001)
    kept = agent["_rows"]["traffic_1"][1]
    assert isinstance(kept, str) and "more than 100,000 rows" in kept
    traffic.read.return_value = _frame(40)
    clock.now += 601
    assert aggregate(sql=count) == [{"n": 40}]
    assert traffic.read.call_count == 2


@pytest.mark.parametrize(
    ("sql", "message"),
    [
        ("DROP TABLE traffic_1", "Send one SELECT statement."),
        ("SELECT 1 FROM traffic_1; DROP TABLE traffic_1", "Send one SELECT statement."),
        ("COPY traffic_1 TO '/tmp/out.csv'", "Send one SELECT statement."),
        ("SELECT 1", "The query must read traffic_1."),
    ],
)
def test_the_duckdb_tool_runs_one_select_on_its_table(agent, sql, message):
    with pytest.raises(ValueError, match=message):
        agent["HANDLERS"]["aggregate_traffic"](sql=sql)


def test_the_duckdb_tool_reads_no_file(agent, tmp_path):
    secret = tmp_path / "secret.csv"
    secret.write_text("a\n1\n")
    with pytest.raises(Exception, match="disabled by configuration"):
        agent["HANDLERS"]["aggregate_traffic"](
            sql=f"SELECT * FROM read_csv('{secret}') WHERE 'traffic_1' <> ''"
        )


def test_the_agent_skills_name_the_external_group_case():
    package = Path(__file__).parents[2] / "hopsworks"
    for path in (
        package / "cli" / "templates" / "hops-agent-builder.md",
        package / "skills" / "agents" / "hops-agent-deployment" / "SKILL.md",
    ):
        text = path.read_text()
        assert "external feature group" in text and "DuckDB" in text, path
        assert "100,000 rows" in text and "hops fg ingest" in text, path


def test_natural_language_in_an_app_is_offered_as_a_chat_agent():
    # Prod system bd3d1670, 2026-12-02: "a web app that i can use natural language to query the
    # dataset" became an app with its own LLM translator, copied from a reference app.
    templates = Path(__file__).parents[2] / "hopsworks" / "cli" / "templates"
    hops = " ".join((templates / "hops.md").read_text().split())
    assert (
        '"a chat over my data", a chat UI or a question box over the data is the agent '
        "piece, never an app that calls a model itself" in hops
    )
    assert "the agent piece is traced and evaluated. In an app, `/hops-piece-app` asks." in hops
    piece = " ".join((templates / "hops-piece-app.md").read_text().split())
    offer = piece[piece.index("An app with natural language") :]
    assert offer.index("asks first") < offer.index("`AskUserQuestion`")
    assert "no option marked (Recommended)" in offer
    assert (
        '"Questions in plain language need a model. Build them as a chat agent on '
        "this project's LLM gateway?\"" in offer
    )
    assert "**Build a chat agent**" in offer and "**App without a model**" in offer
    assert (
        "Never an app that calls a model, the LLM gateway or a provider API itself"
        in offer
    )
    assert "agent: <the agent deployment the app sends questions to, or none>" in piece
    builder = " ".join((templates / "hops-app-builder.md").read_text().split())
    assert (
        "An app never calls a model, the LLM gateway or a provider API itself"
        in builder
    )
    assert '.get_agent_serving().get_agent("<a>")' in builder
    skill = (
        Path(__file__).parents[2]
        / "hopsworks"
        / "skills"
        / "dashboards"
        / "hops-app"
        / "SKILL.md"
    ).read_text()
    assert "## Natural language in an app" in skill and "agent.chat(question" in skill
