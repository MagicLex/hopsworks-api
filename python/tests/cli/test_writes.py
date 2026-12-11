"""CliRunner tests for Phase 2 mutation commands.

We patch the SDK via the shared ``mock_project`` fixture, then reach into the
mock to configure per-command behavior. The aim is coverage of the happy path
plus the most common error branches — not a Hopsworks cluster integration
test.
"""

from __future__ import annotations

import inspect
import json
from datetime import datetime
from unittest import mock

import pytest
from click.testing import CliRunner
from hopsworks.cli.main import cli
from hsfs.builtin_transformations import min_max_scaler
from hsfs.feature_view import FeatureView
from hsfs.serving_key import ServingKey
from hsfs.transformation_function import TransformationFunction


# --- fg delete ------------------------------------------------------------


def test_fg_delete_confirms_and_calls_sdk(mock_project):
    fs = mock_project.get_feature_store.return_value
    fg = mock.MagicMock()
    fg.name, fg.version = "txn", 1
    fs.get_feature_group.return_value = fg
    result = CliRunner().invoke(cli, ["fg", "delete", "txn", "--yes"])
    assert result.exit_code == 0, result.output
    fg.delete.assert_called_once_with(
        force=False, delete_feature_views=False, delete_data=True
    )


def test_fg_delete_force_leaves_feature_views(mock_project):
    fs = mock_project.get_feature_store.return_value
    fg = mock.MagicMock()
    fg.name, fg.version = "txn", 1
    fs.get_feature_group.return_value = fg
    result = CliRunner().invoke(cli, ["fg", "delete", "txn", "--yes", "--force"])
    assert result.exit_code == 0, result.output
    fg.delete.assert_called_once_with(
        force=True, delete_feature_views=False, delete_data=True
    )


def test_fg_delete_cascades_feature_views(mock_project):
    fs = mock_project.get_feature_store.return_value
    fg = mock.MagicMock()
    fg.name, fg.version = "txn", 1
    fs.get_feature_group.return_value = fg
    result = CliRunner().invoke(
        cli, ["fg", "delete", "txn", "--yes", "--delete-feature-views"]
    )
    assert result.exit_code == 0, result.output
    fg.delete.assert_called_once_with(
        force=False, delete_feature_views=True, delete_data=True
    )


def test_fg_delete_keeps_data(mock_project):
    fs = mock_project.get_feature_store.return_value
    fg = mock.MagicMock()
    fg.name, fg.version = "txn", 1
    fs.get_feature_group.return_value = fg
    result = CliRunner().invoke(cli, ["fg", "delete", "txn", "--yes", "--keep-data"])
    assert result.exit_code == 0, result.output
    fg.delete.assert_called_once_with(
        force=False, delete_feature_views=False, delete_data=False
    )


def test_fg_delete_aborts_without_yes(mock_project):
    fs = mock_project.get_feature_store.return_value
    fg = mock.MagicMock()
    fg.name, fg.version = "txn", 1
    fs.get_feature_group.return_value = fg
    # Simulate the user answering "n" to the confirmation prompt.
    result = CliRunner().invoke(cli, ["fg", "delete", "txn"], input="n\n")
    assert result.exit_code != 0
    fg.delete.assert_not_called()


# --- fg append-features ---------------------------------------------------


def test_fg_append_features_parses_and_calls_sdk(mock_project):
    fs = mock_project.get_feature_store.return_value
    fg = mock.MagicMock()
    fg.name, fg.version = "txn", 1
    fs.get_feature_group.return_value = fg
    result = CliRunner().invoke(
        cli,
        [
            "fg",
            "feature",
            "add",
            "txn",
            "--features",
            "score:double:Risk score,tier:string,extra:int:",
        ],
    )
    assert result.exit_code == 0, result.output
    fg.append_features.assert_called_once()
    appended = fg.append_features.call_args.args[0]
    assert [f.name for f in appended] == ["score", "tier", "extra"]
    assert [f.type for f in appended] == ["double", "string", "int"]
    # Optional per-column description: parsed when given, None when omitted
    # (no third field) or empty (a trailing colon).
    assert [f.description for f in appended] == ["Risk score", None, None]


def test_fg_append_features_rejects_bad_spec(mock_project):
    fs = mock_project.get_feature_store.return_value
    fg = mock.MagicMock()
    fg.name, fg.version = "txn", 1
    fs.get_feature_group.return_value = fg
    result = CliRunner().invoke(
        cli, ["fg", "feature", "add", "txn", "--features", "noType"]
    )
    assert result.exit_code != 0
    fg.append_features.assert_not_called()


# --- fg keywords / add / remove -------------------------------------------


def test_fg_keywords_table(mock_project):
    fs = mock_project.get_feature_store.return_value
    fg = mock.MagicMock()
    fg.get_keywords_metadata.return_value = {"prod": datetime(2026, 3, 4, 5, 6, 7)}
    fs.get_feature_group.return_value = fg
    result = CliRunner().invoke(cli, ["fg", "keyword", "list", "txn"])
    assert result.exit_code == 0, result.output
    assert "prod" in result.output
    assert "2026-03-04" in result.output
    # The semantics notice has to be visible, which is why it goes to stderr
    # rather than through the warnings module.
    assert "moved to 'hops fg tag list/add-tag/remove-tag'" in result.output


def test_fg_add_keyword(mock_project):
    fs = mock_project.get_feature_store.return_value
    fg = mock.MagicMock()
    fs.get_feature_group.return_value = fg
    result = CliRunner().invoke(cli, ["fg", "keyword", "add", "txn", "prod"])
    assert result.exit_code == 0, result.output
    fg.add_keywords.assert_called_with(["prod"])
    fg.add_tag.assert_not_called()


def test_fg_add_keyword_value_is_retired(mock_project):
    fs = mock_project.get_feature_store.return_value
    fg = mock.MagicMock()
    fs.get_feature_group.return_value = fg
    result = CliRunner().invoke(
        cli, ["fg", "keyword", "add", "txn", "prod", "--value", "true"]
    )
    assert result.exit_code != 0
    assert "hops fg tag add txn prod" in result.output
    fg.add_keywords.assert_not_called()
    fg.add_tag.assert_not_called()


def test_fg_remove_keyword(mock_project):
    fs = mock_project.get_feature_store.return_value
    fg = mock.MagicMock()
    fs.get_feature_group.return_value = fg
    result = CliRunner().invoke(cli, ["fg", "keyword", "remove", "txn", "prod"])
    assert result.exit_code == 0, result.output
    fg.delete_keyword.assert_called_with("prod")
    fg.delete_tag.assert_not_called()


# --- fg tags / add-tag / remove-tag ---------------------------------------


def test_fg_tags_table(mock_project):
    fs = mock_project.get_feature_store.return_value
    fg = mock.MagicMock()
    fg.get_tags_metadata.return_value = {
        "owner": {"value": {"team": "risk"}, "createdOn": datetime(2026, 3, 4)}
    }
    fs.get_feature_group.return_value = fg
    result = CliRunner().invoke(cli, ["fg", "tag", "list", "txn"])
    assert result.exit_code == 0, result.output
    assert "owner" in result.output


def test_fg_add_tag_parses_json_value(mock_project):
    fs = mock_project.get_feature_store.return_value
    fg = mock.MagicMock()
    fs.get_feature_group.return_value = fg
    result = CliRunner().invoke(
        cli, ["fg", "tag", "add", "txn", "owner", "--value", '{"team": "risk"}']
    )
    assert result.exit_code == 0, result.output
    fg.add_tag.assert_called_with(name="owner", value={"team": "risk"})


def test_fg_remove_tag(mock_project):
    fs = mock_project.get_feature_store.return_value
    fg = mock.MagicMock()
    fs.get_feature_group.return_value = fg
    result = CliRunner().invoke(cli, ["fg", "tag", "remove", "txn", "owner"])
    assert result.exit_code == 0, result.output
    fg.delete_tag.assert_called_with("owner")


# --- fg stats --------------------------------------------------------------


def test_fg_stats_compute(mock_project):
    fs = mock_project.get_feature_store.return_value
    fg = mock.MagicMock()
    fs.get_feature_group.return_value = fg
    result = CliRunner().invoke(cli, ["fg", "stats", "compute", "txn"])
    assert result.exit_code == 0, result.output
    fg.compute_statistics.assert_called_once()


# --- fg search -------------------------------------------------------------


def test_fg_search_passes_vector_and_k(mock_project):
    fs = mock_project.get_feature_store.return_value
    fg = mock.MagicMock()
    fg.find_neighbors.return_value = [(0.99, [1, 2.0]), (0.80, [3, 4.0])]
    fs.get_feature_group.return_value = fg
    result = CliRunner().invoke(
        cli, ["fg", "search", "docs", "--vector", "0.1,0.2,0.3", "--k", "2"]
    )
    assert result.exit_code == 0, result.output
    fg.find_neighbors.assert_called_with(embedding=[0.1, 0.2, 0.3], col=None, k=2)


def test_fg_search_rejects_bad_vector(mock_project):
    result = CliRunner().invoke(
        cli, ["fg", "search", "docs", "--vector", "not-a-number"]
    )
    assert result.exit_code != 0
    assert "vector" in result.output.lower()


# --- fg insert (synthetic) -------------------------------------------------


def test_fg_insert_generate_calls_sdk(mock_project):
    fs = mock_project.get_feature_store.return_value
    feat = mock.MagicMock()
    feat.name, feat.type = "id", "bigint"
    fg = mock.MagicMock()
    fg.name, fg.version = "txn", 1
    fg.features = [feat]
    fg.insert.return_value = (None, None)
    fs.get_feature_group.return_value = fg
    result = CliRunner().invoke(cli, ["fg", "insert", "txn", "--generate", "3"])
    assert result.exit_code == 0, result.output
    assert fg.insert.called
    df = fg.insert.call_args[0][0]
    assert len(df) == 3
    assert list(df.columns) == ["id"]


@pytest.mark.parametrize(
    ("flags", "statistics"), [([], None), (["--no-statistics"], False)]
)
def test_fg_create_statistics_flag(mock_project, flags, statistics):
    fs = mock_project.get_feature_store.return_value
    result = CliRunner().invoke(
        cli, ["fg", "create", "orders", "--primary-key", "id", *flags]
    )
    assert result.exit_code == 0, result.output
    kwargs = fs.create_feature_group.call_args.kwargs
    assert kwargs.get("statistics_config") is statistics


def test_fg_insert_generate_matches_narrow_int_types(mock_project):
    fs = mock_project.get_feature_store.return_value
    fg = mock.MagicMock()
    fg.features = [mock.MagicMock(type="int"), mock.MagicMock(type="bigint")]
    fg.features[0].name, fg.features[1].name = "won", "id"
    fg.insert.return_value = (None, None)
    fs.get_feature_group.return_value = fg
    result = CliRunner().invoke(cli, ["fg", "insert", "labels", "--generate", "3"])
    assert result.exit_code == 0, result.output
    df = fg.insert.call_args[0][0]
    assert str(df["won"].dtype) == "Int32"
    assert str(df["id"].dtype) == "Int64"


# --- fv create -------------------------------------------------------------


def test_fv_create_parses_joins(mock_project):
    fs = mock_project.get_feature_store.return_value
    base = mock.MagicMock()
    other = mock.MagicMock()
    query = mock.MagicMock()
    base.select_all.return_value = query
    query.join.return_value = query
    fs.get_feature_group.side_effect = lambda name, version=None: (
        base if name == "transactions" else other
    )
    created = mock.MagicMock()
    created.name, created.version = "enriched", 1
    fs.create_feature_view.return_value = created
    result = CliRunner().invoke(
        cli,
        [
            "fv",
            "create",
            "enriched",
            "--feature-group",
            "transactions",
            "--join",
            "products LEFT product_id=id p_",
        ],
    )
    assert result.exit_code == 0, result.output
    fs.create_feature_view.assert_called_once()


def test_fv_create_joins_on_a_composite_key(mock_project):
    fs = mock_project.get_feature_store.return_value
    base = mock.MagicMock()
    query = mock.MagicMock()
    base.select_all.return_value = query
    query.join.return_value = query
    fs.get_feature_group.side_effect = lambda name, version=None: base
    created = mock.MagicMock()
    created.name, created.version = "deals", 1
    fs.create_feature_view.return_value = created
    result = CliRunner().invoke(
        cli,
        [
            "fv",
            "create",
            "deals",
            "--feature-group",
            "deal_snapshots",
            "--join",
            "deal_labels LEFT deal_id,snapshot_date",
        ],
    )
    assert result.exit_code == 0, result.output
    kwargs = query.join.call_args.kwargs
    assert kwargs["on"] == ["deal_id", "snapshot_date"]
    assert kwargs["left_on"] is None


def _base_fg(*names):
    base = mock.MagicMock()
    base.features = [mock.MagicMock() for _ in names]
    for f, n in zip(base.features, names, strict=True):
        f.name = n
    return base


def _fv_create(*extra):
    return CliRunner().invoke(
        cli, ["fv", "create", "orders_returns", "--feature-group", "orders:1", *extra]
    )


def test_fv_create_except_refuses_an_unknown_column(mock_project):
    fs = mock_project.get_feature_store.return_value
    fs.get_feature_group.return_value = _base_fg("order_id", "order_ts", "returned")
    result = _fv_create("--except", "order_id,ordr_ts", "--labels", "returned")
    assert result.exit_code == 2, result.output
    assert "ordr_ts" in result.output and "--except" in result.output
    fs.create_feature_view.assert_not_called()


def test_fv_create_except_refuses_a_label(mock_project):
    fs = mock_project.get_feature_store.return_value
    fs.get_feature_group.return_value = _base_fg("order_id", "returned")
    result = _fv_create("--except", "order_id,returned", "--labels", "returned")
    assert result.exit_code == 2, result.output
    assert "returned" in result.output and "label" in result.output
    fs.create_feature_view.assert_not_called()


def test_fv_create_leaves_out_the_except_columns(mock_project):
    fs = mock_project.get_feature_store.return_value
    base = _base_fg("order_id", "order_ts", "returned")
    fs.get_feature_group.return_value = base
    created = mock.MagicMock()
    created.name, created.version = "orders_returns", 1
    fs.create_feature_view.return_value = created
    result = CliRunner().invoke(
        cli,
        [
            "fv",
            "create",
            "orders_returns",
            "--feature-group",
            "orders:1",
            "--except",
            "order_id, order_ts",
            "--labels",
            "returned",
        ],
    )
    assert result.exit_code == 0, result.output
    base.select_except.assert_called_once_with(["order_id", "order_ts"])
    base.select_all.assert_not_called()
    query = fs.create_feature_view.call_args.kwargs["query"]
    assert query is base.select_except.return_value


# --- fv get ----------------------------------------------------------------


def test_fv_get_parses_entry(mock_project):
    fs = mock_project.get_feature_store.return_value
    fv = mock.MagicMock()
    fg = mock.Mock(id=1)
    fg.get_feature.side_effect = lambda name: mock.Mock(
        type={"id": "bigint", "region": "string"}[name]
    )
    fv.query.featuregroups = [fg]
    fv.serving_keys = [
        ServingKey(name, 0, feature_group=fg) for name in ("id", "region")
    ]
    fv.get_feature_vector.return_value = [1, 2, 3]
    fs.get_feature_view.return_value = fv
    result = CliRunner().invoke(
        cli, ["--json", "fv", "lookup", "enriched", "--entry", "id=42,region=eu"]
    )
    assert result.exit_code == 0, result.output
    payload = json.loads(result.stdout)
    assert payload["entry"] == {"id": 42, "region": "eu"}
    assert payload["vector"] == [1, 2, 3]


# --- fv delete -------------------------------------------------------------


def test_fv_delete_force(mock_project):
    fs = mock_project.get_feature_store.return_value
    fv = mock.MagicMock()
    fv.version = 1
    fs.get_feature_view.return_value = fv
    result = CliRunner().invoke(cli, ["fv", "delete", "enriched", "--yes", "--force"])
    assert result.exit_code == 0, result.output
    fv.delete.assert_called_with(force=True)


# --- td --------------------------------------------------------------------


def test_td_compute_without_split(mock_project):
    fs = mock_project.get_feature_store.return_value
    fv = mock.MagicMock()
    fv.create_training_data.return_value = (5, mock.MagicMock())
    fs.get_feature_view.return_value = fv
    result = CliRunner().invoke(cli, ["td", "compute", "enriched", "--fv-version", "1"])
    assert result.exit_code == 0, result.output
    fv.create_training_data.assert_called_once()


def test_td_compute_with_split(mock_project):
    fs = mock_project.get_feature_store.return_value
    fv = mock.MagicMock()
    fv.create_train_test_split.return_value = (7, mock.MagicMock())
    fs.get_feature_view.return_value = fv
    result = CliRunner().invoke(
        cli,
        [
            "td",
            "compute",
            "enriched",
            "--fv-version",
            "1",
            "--split",
            "train:0.8,test:0.2",
        ],
    )
    assert result.exit_code == 0, result.output
    fv.create_train_test_split.assert_called_once()
    # The method raises on a keyword it does not declare.
    declared = inspect.signature(FeatureView.create_train_test_split).parameters
    assert set(fv.create_train_test_split.call_args.kwargs) <= set(declared) - {
        "kwargs"
    }


def test_td_compute_with_split_refuses_a_time_window(mock_project):
    fs = mock_project.get_feature_store.return_value
    fv = mock.MagicMock()
    fs.get_feature_view.return_value = fv
    result = CliRunner().invoke(
        cli,
        [
            "td",
            "compute",
            "enriched",
            "--fv-version",
            "1",
            "--split",
            "train:0.8,test:0.2",
            "--start-time",
            "2024-01-01",
        ],
    )
    assert result.exit_code == 2, result.output
    assert "cannot be used with --split" in result.output
    fv.create_train_test_split.assert_not_called()


# --- model register --------------------------------------------------------


def test_model_register_uses_framework_section(mock_project, tmp_path):
    # Stage a fake artifact.
    artifact = tmp_path / "model.pkl"
    artifact.write_bytes(b"\x00")
    mr = mock.MagicMock()
    model = mock.MagicMock()
    model.name, model.version = "fraud", 1
    mr.sklearn.create_model.return_value = model
    mock_project.get_model_registry.return_value = mr
    result = CliRunner().invoke(
        cli,
        [
            "model",
            "register",
            "fraud",
            str(artifact),
            "--framework",
            "sklearn",
            "--metrics",
            "accuracy=0.95",
        ],
    )
    assert result.exit_code == 0, result.output
    mr.sklearn.create_model.assert_called_once()
    kwargs = mr.sklearn.create_model.call_args.kwargs
    assert kwargs["name"] == "fraud"
    assert kwargs["metrics"] == {"accuracy": 0.95}
    model.save.assert_called_with(str(artifact))


def test_model_register_rejects_unknown_framework(mock_project, tmp_path):
    artifact = tmp_path / "m.pkl"
    artifact.write_bytes(b"\x00")
    result = CliRunner().invoke(
        cli, ["model", "register", "x", str(artifact), "--framework", "zebra"]
    )
    assert result.exit_code != 0


# --- model download / delete ----------------------------------------------


def test_model_download(mock_project):
    mr = mock.MagicMock()
    model = mock.MagicMock()
    model.download.return_value = "/tmp/fraud_v1"
    mr.get_model.return_value = model
    mock_project.get_model_registry.return_value = mr
    result = CliRunner().invoke(
        cli, ["model", "download", "fraud", "--version", "1", "--output", "/tmp/out"]
    )
    assert result.exit_code == 0, result.output
    model.download.assert_called_with(local_path="/tmp/out")


def test_model_delete_requires_version(mock_project):
    result = CliRunner().invoke(cli, ["model", "delete", "fraud"])
    assert result.exit_code != 0


# --- transformation list ---------------------------------------------------


def test_transformation_list(mock_project):
    fs = mock_project.get_feature_store.return_value
    fs.get_transformation_functions.return_value = [
        TransformationFunction(
            featurestore_id=fs.id, hopsworks_udf=min_max_scaler, version=2, id=1
        )
    ]
    result = CliRunner().invoke(cli, ["transformation", "list"])
    assert result.exit_code == 0, result.output
    assert "min_max_scaler" in result.output
    assert "double" in result.output


# --- transformation create (file parsing) ----------------------------------


def test_transformation_create_from_file(mock_project, tmp_path):
    src = tmp_path / "scaler.py"
    src.write_text(
        "from hsfs.hopsworks_udf import udf\n\n"
        "@udf(float)\n"
        "def double_it(x):\n"
        "    return x * 2\n"
    )
    fs = mock_project.get_feature_store.return_value
    created_tf = mock.MagicMock()
    created_tf.version = 1
    fs.create_transformation_function.return_value = created_tf
    # Patch the @udf decorator so it returns a callable without hitting hsfs
    # decorator internals that require a live connection.
    with mock.patch("hsfs.hopsworks_udf.udf", return_value=lambda fn: fn):
        result = CliRunner().invoke(
            cli, ["transformation", "create", "--file", str(src)]
        )
    assert result.exit_code == 0, result.output
    fs.create_transformation_function.assert_called_once()


def test_transformation_create_rejects_no_source(mock_project):
    result = CliRunner().invoke(cli, ["transformation", "create"])
    assert result.exit_code != 0


@pytest.mark.parametrize(
    "src",
    [
        "def no_decorator(x): return x",
        "from hsfs.hopsworks_udf import udf\n\n@udf(float)\ndef a(x): return x\n@udf(float)\ndef b(x): return x\n",
    ],
)
def test_transformation_create_validates_single_udf(mock_project, tmp_path, src):
    f = tmp_path / "bad.py"
    f.write_text(src)
    result = CliRunner().invoke(cli, ["transformation", "create", "--file", str(f)])
    assert result.exit_code != 0
