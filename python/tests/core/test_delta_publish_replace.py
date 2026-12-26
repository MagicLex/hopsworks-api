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
import signal
import subprocess
import sys
import textwrap

import pyarrow as pa
import pyarrow.parquet as pq
import pytest
from hopsworks_common.client.exceptions import FeatureStoreException
from hsfs import engine, feature_group
from hsfs.core import feature_group_engine
from hsfs.core.delta_engine import DeltaEngine
from hsfs.engine import python as python_engine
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


def test_a_publish_holds_few_bytes_at_once(delta, stage):
    """A document is a row like any other, so rows alone bound no memory."""
    delta.STAGE_ROW_GROUP = (1000, 100_000)
    delta.PUBLISH_BATCH = (1000, 20_000)
    delta.PUBLISH_ROW_GROUP = (1000, 250_000)
    documents = pa.table(
        {"id": range(100), "v": [f"{i:05d}" * 2000 for i in range(100)]}
    )
    delta._stage_batch(documents, stage)
    (staged,) = delta._staged_files(stage)
    groups = pq.read_metadata(staged)
    assert {groups.row_group(i).num_rows for i in range(groups.num_row_groups)} <= {
        9,
        1,
    }
    batches = list(delta._staged_rows([staged], documents.schema))
    assert max(batch.num_rows for batch in batches) == 1

    delta._publish_replace(stage, 100, RUN)

    (file,) = _table(delta).file_uris()
    written = pq.read_metadata(file)
    rows = [written.row_group(i).num_rows for i in range(written.num_row_groups)]
    assert max(rows) <= 25 and sum(rows) == 100
    assert written.row_group(0).column(0).compression == "SNAPPY"
    assert _read(delta) == dict(
        zip(range(100), documents["v"].to_pylist(), strict=True)
    )


def test_documents_after_many_short_rows_are_bounded_too(delta, stage):
    delta.STAGE_ROW_GROUP = (1000, 100_000)
    delta.PUBLISH_ROW_GROUP = (100_000, 250_000)
    documents = pa.table(
        {"id": range(20000, 20100), "v": [f"{i:05d}" * 2000 for i in range(100)]}
    )
    delta._stage_batch(_rows(range(20000)), stage)
    delta._stage_batch(documents, stage)
    delta._publish_replace(stage, 20100, RUN)
    (file,) = _table(delta).file_uris()
    written = pq.read_metadata(file)
    rows = [written.row_group(i).num_rows for i in range(written.num_row_groups)]
    assert max(rows) <= 25 and sum(rows) == 20100


def test_a_last_batch_of_one_row_keeps_the_row_groups(delta, stage):
    """Each column of a row group has headers of its own, so one row alone looks ten times as wide as it is."""
    names = [f"c{i}" for i in range(100)]
    delta._feature_group.features.extend(Feature(name, "bigint") for name in names)

    def numbers(ids):
        columns = {name: [i * 7919 for i in ids] for name in names}
        return pa.table({"id": list(ids), "v": ["x"] * len(ids), **columns})

    delta.PUBLISH_ROW_GROUP = (128 * 1024, 4 * 1024 * 1024)
    delta._stage_batch(numbers(range(20000)), stage)
    delta._stage_batch(numbers([20000]), stage)
    delta._publish_replace(stage, 20001, RUN)
    (file,) = _table(delta).file_uris()
    written = pq.read_metadata(file)
    assert written.row_group(0).num_rows > 3000
    assert written.num_rows == 20001


def test_narrow_rows_are_bounded_by_their_number(delta, stage):
    delta.PUBLISH_ROW_GROUP = (2000, 64 * 1024 * 1024)
    delta._stage_batch(_rows(range(5000)), stage)
    delta._publish_replace(stage, 5000, RUN)
    (file,) = _table(delta).file_uris()
    written = pq.read_metadata(file)
    assert [written.row_group(i).num_rows for i in range(3)] == [2000, 2000, 1000]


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


@pytest.mark.parametrize(("kept", "rows"), [(0, 100), (40, 100), (10, 30)])
def test_the_online_table_never_holds_the_old_rows_and_the_new_ones(
    delta, stage, group, mocker, kept, rows
):
    """The writes and deletes in the order they are sent, played on a table of 100 keys, of which some stay."""
    old = set(range(100))
    deltalake.write_deltalake(delta._get_delta_rs_location(), _rows(sorted(old), "old"))
    new = [*range(kept), *range(1000, 1000 + rows - kept)]
    for start in range(0, rows, 20):
        delta._stage_batch(_rows(new[start : start + 20]), stage)
    delta._publish_replace(stage, rows, RUN)
    engine = mocker.patch("hsfs.engine._get_instance").return_value
    query = mocker.patch.object(group, "select").return_value
    query.read.return_value = _rows(sorted(old)).select(["id"]).to_pandas()
    table, seen = set(old), []

    def write(_group, batch, *_):
        table.update(batch["id"])
        seen.append(set(table))

    def delete(_group, batch, _options):
        table.difference_update(batch["id"])
        seen.append(set(table))

    engine._write_dataframe_kafka.side_effect = write
    engine._delete_dataframe_kafka.side_effect = delete

    feature_group_engine.FeatureGroupEngine._replace_online(group, delta, stage, {})

    assert table == set(new)
    assert max(len(keys) for keys in seen) == 100
    assert all(set(range(kept)) <= keys for keys in seen)


def test_a_batch_whose_writer_dies_in_the_middle_is_no_batch(stage):
    """The kernel ends the writer at 4 KB of a larger file, which leaves a part of it on disk."""
    pytest.importorskip("resource")
    writer = textwrap.dedent(
        """
        import resource, signal, sys
        import pyarrow as pa, pyarrow.parquet
        from hsfs.core.delta_engine import DeltaEngine

        batch = pa.table({"id": range(20000), "v": [str(i * 7919) for i in range(20000)]})
        delta = DeltaEngine.__new__(DeltaEngine)
        delta._replace_target = lambda: (None, batch.schema)
        signal.signal(signal.SIGXFSZ, signal.SIG_DFL)
        resource.setrlimit(resource.RLIMIT_CORE, (0, 0))
        resource.setrlimit(resource.RLIMIT_FSIZE, (4096, 4096))
        delta._stage_batch(batch, sys.argv[1])
        """
    )
    ended = subprocess.run(
        [sys.executable, "-B", "-c", writer, stage], capture_output=True, timeout=120
    )
    assert ended.returncode == -signal.SIGXFSZ, ended.stderr
    (part,) = os.listdir(stage)
    assert os.path.getsize(os.path.join(stage, part)) == 4096
    assert DeltaEngine._staged_files(stage) == []


def test_insert_with_a_stage_leaves_both_stores_as_they_are(
    group, tmp_path, stage, monkeypatch, mocker
):
    """The whole way of `fg.insert` down to the staged file; only the calls to the backend and to Kafka are recorded."""
    group._online_enabled = True
    location = str(tmp_path / "table")
    deltalake.write_deltalake(location, _rows([1], "old"))
    executor = python_engine.Engine()
    monkeypatch.setattr(engine, "_get_instance", lambda: executor)
    monkeypatch.setattr(DeltaEngine, "_setup_delta_rs", lambda self: None)
    monkeypatch.setattr(DeltaEngine, "_get_delta_rs_location", lambda self: location)
    monkeypatch.setattr(DeltaEngine, "_get_delta_rs_storage_options", lambda self: {})
    mocker.patch.object(group._great_expectation_engine, "_validate", return_value=None)
    kafka = mocker.patch.object(executor, "_write_dataframe_kafka")
    commit = mocker.patch("hsfs.core.feature_group_api.FeatureGroupApi._commit")
    group.statistics_config = False

    group.insert(
        _rows([1, 2]).to_pandas(), write_options={"replace": True, "stage": stage}
    )

    (file,) = DeltaEngine._staged_files(stage)
    assert pq.read_table(file).to_pydict() == {"id": [1, 2], "v": ["new", "new"]}
    table = deltalake.DeltaTable(location)
    assert table.version() == 0
    assert table.to_pyarrow_table().to_pydict() == {"id": [1], "v": ["old"]}
    kafka.assert_not_called()
    commit.assert_not_called()


def test_an_upsert_keeps_the_last_of_two_rows_in_one_batch(delta, stage):
    deltalake.write_deltalake(delta._get_delta_rs_location(), _rows([1], "old"))
    batch = pa.table({"id": [1, 1, 2, None], "v": ["a", "b", "c", "d"]})
    delta._stage_batch(batch, stage)
    delta._stage_batch(pa.table({"id": [2, None], "v": ["e", "f"]}), stage)

    delta._publish_replace(stage, 6, RUN, merge=True)

    assert _read(delta) == {1: "b", 2: "e", None: "f"}
    assert _table(delta).version() == 1


def test_an_upsert_holds_more_rows_than_the_reader_takes_at_once(delta, stage):
    ids = [i % 3000 for i in range(5000)]
    delta._stage_batch(pa.table({"id": ids, "v": [str(i) for i in range(5000)]}), stage)
    delta._stage_batch(_rows(range(2500, 3500), "second"), stage)
    delta._publish_replace(stage, 6000, RUN, merge=True)
    assert _read(delta) == {
        **{i: str(i + 3000 if i < 2000 else i) for i in range(2500)},
        **dict.fromkeys(range(2500, 3500), "second"),
    }


@pytest.mark.parametrize("setting", ["clustered", "old layout"])
def test_a_group_that_delta_rs_may_not_write_is_refused(delta, stage, setting, mocker):
    delta._stage_batch(_rows([1]), stage)
    if setting == "clustered":
        mocker.patch.object(delta, "_cluster_columns", return_value=["v"])
    else:
        delta._feature_group._partitioned_by = ["day"]
    for write in (
        lambda: delta._stage_batch(_rows([2]), stage),
        lambda: delta._publish_replace(stage, 1, RUN),
    ):
        with pytest.raises(FeatureStoreException, match="clustered|removed"):
            write()
    assert len(delta._staged_files(stage)) == 1
    assert not os.path.exists(delta._get_delta_rs_location())


def test_a_column_of_empty_lists_has_values(delta, stage):
    delta._feature_group.features.append(Feature("tags", "array<string>"))
    lists = pa.list_(pa.string())
    deltalake.write_deltalake(
        delta._get_delta_rs_location(),
        _rows([1], "old").append_column("tags", pa.array([["a"]], lists)),
    )
    delta._stage_batch(
        _rows([1, 2]).append_column("tags", pa.array([[], []], lists)), stage
    )
    delta._publish_replace(stage, 2, RUN)
    # The file itself: delta-rs logs a null count for empty lists that to_pyarrow_table then takes for null lists.
    (file,) = _table(delta).file_uris()
    assert pq.read_table(file)["tags"].to_pylist() == [[], []]


def test_our_own_commit_is_registered_after_another_writers(delta, stage, mocker):
    location = delta._get_delta_rs_location()
    deltalake.write_deltalake(location, _rows([1], "old"))
    delta._stage_batch(_rows([1, 2, 3]), stage)
    write = deltalake.write_deltalake

    def and_another_writer(*args, **kwargs):
        write(*args, **kwargs)
        write(location, _rows([7], "theirs"), mode="append")

    mocker.patch.object(deltalake, "write_deltalake", and_another_writer)
    delta._publish_replace(stage, 3, RUN)

    commit = delta._feature_group_api._commit.call_args.args[1]
    assert commit.rows_inserted == 3
    assert _table(delta).version() == 2
