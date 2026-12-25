#
#   Copyright 2025 Hopsworks AB
#
#   Licensed under the Apache License, Version 2.0 (the "License");
#   you may not use this file except in compliance with the License.
#   You may obtain a copy of the License at
#
#       http://www.apache.org/licenses/LICENSE-2.0
#
#   Unless required by applicable law or agreed to in writing, software
#   distributed under the License is distributed on an "AS IS" BASIS,
#   WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied.
#   See the License for the specific language governing permissions and
#   limitations under the License.
#

"""A staged replace on a real Delta table on disk; only the backend's commit call is recorded."""

import os

import pyarrow as pa
import pyarrow.parquet as pq
import pytest
from hopsworks_common.client.exceptions import FeatureStoreException
from hsfs import feature_group
from hsfs.core import feature_group_engine
from hsfs.core.delta_engine import DeltaEngine
from hsfs.feature import Feature


deltalake = pytest.importorskip("deltalake")
RUN = {"app_id": "load-7", "version": 1}


@pytest.fixture
def group():
    return feature_group.FeatureGroup(
        name="t",
        version=1,
        featurestore_id=1,
        primary_key=["id"],
        partition_key=[],
        time_travel_format="DELTA",
        online_enabled=False,
        features=[Feature("id", "bigint", primary=True), Feature("v", "string")],
        id=1,
    )


@pytest.fixture
def delta(group, tmp_path, mocker):
    engine = DeltaEngine.__new__(DeltaEngine)
    engine._feature_group = group
    engine._feature_group_api = mocker.Mock()
    engine._get_delta_rs_location = lambda: str(tmp_path / "table")
    engine._get_delta_rs_storage_options = dict
    return engine


@pytest.fixture
def stage(tmp_path):
    folder = tmp_path / "stage"
    folder.mkdir()
    return str(folder)


def _rows(ids, v="new"):
    return pa.table({"id": list(ids), "v": pa.array([v] * len(ids), pa.string())})


def _table(delta):
    return deltalake.DeltaTable(delta._get_delta_rs_location())


def _read(delta):
    data = _table(delta).to_pyarrow_table().sort_by("id")
    return dict(zip(data["id"].to_pylist(), data["v"].to_pylist(), strict=True))


def test_batches_become_one_commit_and_the_version_before_stays(delta, stage):
    deltalake.write_deltalake(delta._get_delta_rs_location(), _rows(range(5), "old"))
    delta._stage_batch(_rows([0, 1]), stage)
    delta._stage_batch(_rows([2, 9]), stage)
    assert _read(delta) == dict.fromkeys(range(5), "old")

    delta._publish_replace(stage, 4, RUN)

    assert _read(delta) == dict.fromkeys([0, 1, 2, 9], "new")
    assert _table(delta).version() == 1
    delta._feature_group_api._commit.assert_called_once()


def test_the_first_write_makes_the_table(delta, stage):
    delta._stage_batch(_rows([1]), stage)
    delta._publish_replace(stage, 1, RUN)
    assert _read(delta) == {1: "new"}
    assert _table(delta).version() == 0


def test_a_column_without_a_value_is_refused_unless_allowed(delta, stage):
    deltalake.write_deltalake(delta._get_delta_rs_location(), _rows([1], "old"))
    delta._stage_batch(pa.table({"id": [1, 2]}), stage)
    with pytest.raises(FeatureStoreException, match="has a value in v"):
        delta._publish_replace(stage, 2, RUN)
    assert _read(delta) == {1: "old"}

    delta._publish_replace(stage, 2, RUN, allow_empty=True)
    assert _read(delta) == {1: None, 2: None}


def test_no_rows_are_refused_unless_allowed(delta, stage):
    deltalake.write_deltalake(delta._get_delta_rs_location(), _rows([1], "old"))
    with pytest.raises(FeatureStoreException, match="has a value in id, v"):
        delta._publish_replace(stage, 0, RUN)
    delta._publish_replace(stage, 0, RUN, allow_empty=True)
    assert _read(delta) == {}


def test_a_field_that_may_not_be_null_takes_a_staged_batch(delta, stage):
    schema = pa.schema(
        [pa.field("id", pa.int64(), nullable=False), pa.field("v", pa.string())]
    )
    deltalake.write_deltalake(
        delta._get_delta_rs_location(), _rows([1], "old").cast(schema)
    )
    delta._stage_batch(_rows([1, 2]), stage)
    delta._publish_replace(stage, 2, RUN)
    assert _read(delta) == {1: "new", 2: "new"}


def test_an_upsert_of_batches_keeps_the_last_row_of_a_key(delta, stage):
    deltalake.write_deltalake(delta._get_delta_rs_location(), _rows([1], "old"))
    delta._stage_batch(_rows([1, 2], "first"), stage)
    delta._stage_batch(_rows([2, 3], "second"), stage)
    delta._publish_replace(stage, 4, RUN, merge=True)
    assert _read(delta) == {1: "first", 2: "second", 3: "second"}


def test_the_online_keys_that_are_gone_are_deleted(delta, stage, group, mocker):
    deltalake.write_deltalake(delta._get_delta_rs_location(), _rows([1, 2], "old"))
    delta._stage_batch(_rows([2, 3]), stage)
    delta._publish_replace(stage, 2, RUN)
    engine = mocker.patch("hsfs.engine._get_instance").return_value
    # 7 was left online by a run that ended before its deletes; 1 is in the version before only.
    query = mocker.patch.object(group, "select").return_value
    query.read.return_value = _rows([2, 7]).select(["id"]).to_pandas()

    feature_group_engine.FeatureGroupEngine._replace_online(group, delta, stage, {})

    written = [
        c.args[1]["id"].tolist() for c in engine._write_dataframe_kafka.mock_calls
    ]
    assert written == [[2, 3]]
    deleted = engine._delete_dataframe_kafka.call_args.args[1]
    assert sorted(deleted["id"]) == [1, 7]


def test_a_file_is_staged_whole_or_not_at_all(delta, stage, mocker):
    mocker.patch.object(pq, "write_table", side_effect=OSError("disk full"))
    with pytest.raises(OSError, match="disk full"):
        delta._stage_batch(_rows([1]), stage)
    assert not [f for f in os.listdir(stage) if f.endswith(".parquet")]
