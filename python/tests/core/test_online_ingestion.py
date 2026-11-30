#
#   Copyright 2026 Hopsworks AB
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
import itertools
import json
import threading
import warnings
from datetime import datetime, timedelta
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest
import requests
from hopsworks_common.client import auth
from hopsworks_common.client.base import Client
from hopsworks_common.client.exceptions import OnlineIngestionException
from hsfs.core import online_ingestion
from hsfs.core.online_ingestion_failure import OnlineIngestionFailure
from hsfs.core.online_ingestion_result import OnlineIngestionResult


class _StillWaiting(Exception):
    pass


# The ronDb section of GET /project/{id}/quotas, recorded on minihops 2026-11-30 (HABLE-321 probes): a 1 MB quota
# with the project over it (probe-2.txt:23), a 100 MB quota with nothing written (probe-1.txt:36) and no quota
# (probe-1.txt:26).
RONDB_OVER_QUOTA = {
    "inMemorySizeMB": 1,
    "diskSpaceSizeGB": 0,
    "ratePerSecValue": 0,
    "maxTransactionSizeValue": 0,
    "maxParallelTransactionsValue": 0,
    "maxParallelComplexQueriesValue": 0,
    "quotaSet": True,
    "inMemoryUsageMB": 1.0435791,
    "diskSpaceUsageGB": 0.0,
}
RONDB_UNDER_QUOTA = dict(RONDB_OVER_QUOTA, inMemorySizeMB=100, inMemoryUsageMB=0.0)
RONDB_NO_QUOTA = {"quotaSet": False, "inMemoryUsageMB": 0.0, "diskSpaceUsageGB": 0.0}


def _quotas(ron_db):
    # the rest of the recorded answer (probe-1.txt:26), which the read ignores
    return {
        "hdfsUsage": 9.153038e-06,
        "hdfsQuota": 10.0,
        "featurestoreUsage": 0.0,
        "featurestoreQuota": 10.0,
        "kafkaNumTopics": 0,
        "kafkaMaxNumTopics": 10,
        "onlineNumTables": 0,
        "onlineMaxNumTables": 50,
        "ronDb": ron_db,
        "computeCpu": 4.0,
        "computeMemoryMb": 16384.0,
        "computeGpus": 0,
    }


class _HopsworksHandler(BaseHTTPRequestHandler):
    def do_GET(self):
        self.server.paths.append(self.path)
        status, body = self.server.queued.pop(0) if self.server.queued else self.server.answer
        payload = json.dumps(body).encode()
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(payload)))
        self.end_headers()
        self.wfile.write(payload)

    def log_message(self, format, *args):
        pass


@pytest.fixture
def hopsworks(mocker):
    """A local HTTP server in Hopsworks' place, reached through the SDK's own client; it answers `answer`."""
    server = ThreadingHTTPServer(("127.0.0.1", 0), _HopsworksHandler)
    server.paths, server.answer, server.queued = [], (200, _quotas(RONDB_NO_QUOTA)), []
    threading.Thread(
        target=server.serve_forever, kwargs={"poll_interval": 0.01}, daemon=True
    ).start()
    hopsworks_client = Client()
    hopsworks_client._connected = True
    hopsworks_client._base_url = f"http://127.0.0.1:{server.server_port}"
    hopsworks_client._auth = auth.ApiKeyAuth("key.secret")
    hopsworks_client._verify = False
    hopsworks_client._session = requests.Session()
    hopsworks_client._session.trust_env = False
    hopsworks_client._project_id = 119
    mocker.patch("hopsworks_common.client._get_instance", return_value=hopsworks_client)
    yield server
    hopsworks_client._session.close()
    server.shutdown()
    server.server_close()


def _log_arguments(**overrides):
    # onlinefs logs every argument as a string
    arguments = {
        "failure_type": "USER_DATA",
        "failure_reason": "ClusterJUserException: Data length 300 too long for column 'name'",
        "topic": "119_onlinefs",
        "partition": "2",
        "offset": "41",
        "record_key": "id_7",
        "feature_group_id": "119",
        "online_ingestion_id": "5",
    }
    arguments.update(overrides)
    return arguments


class TestOnlineIngestionFailure:
    def test_from_log_arguments(self):
        # Act
        failure = OnlineIngestionFailure._from_log_arguments(_log_arguments())

        # Assert
        assert failure.failure_type == "USER_DATA"
        assert "too long for column" in failure.failure_reason
        assert failure.topic == "119_onlinefs"
        assert failure.partition == 2
        assert failure.offset == 41
        assert failure.record_key == "id_7"
        assert failure.feature_group_id == 119
        assert failure.online_ingestion_id == 5

    def test_from_log_arguments_missing_fields(self):
        # Arrange
        # a record that failed before it could be attributed to a feature group carries only its
        # Kafka coordinates
        arguments = {
            "failure_type": "ROW_CREATION",
            "topic": "119_onlinefs",
            "partition": "0",
            "offset": "3",
        }

        # Act
        failure = OnlineIngestionFailure._from_log_arguments(arguments)

        # Assert
        assert failure.failure_type == "ROW_CREATION"
        assert failure.failure_reason is None
        assert failure.feature_group_id is None
        assert failure.online_ingestion_id is None
        assert failure.offset == 3

    def test_from_log_arguments_unparsable_numbers(self):
        # Act
        # LogArgument renders a null value as an empty string
        failure = OnlineIngestionFailure._from_log_arguments(
            _log_arguments(offset="", partition="not-a-number")
        )

        # Assert
        assert failure.offset is None
        assert failure.partition is None

    def test_to_dict(self):
        # Act
        failure = OnlineIngestionFailure._from_log_arguments(_log_arguments())

        # Assert
        assert failure.to_dict()["recordKey"] == "id_7"
        assert failure.to_dict()["failureType"] == "USER_DATA"


class TestOnlineIngestion:
    def _ingestion(self, mocker, hits):
        mocker.patch("hopsworks_common.client._get_instance")
        singleton = mocker.patch("hsfs.core.online_ingestion.OpenSearchClientSingleton")
        singleton.return_value._search.return_value = {"hits": {"hits": hits}}

        feature_group = mocker.Mock()
        feature_group.id = 119
        ingestion = online_ingestion.OnlineIngestion(
            id=5, num_entries=10, feature_group=feature_group
        )
        return ingestion, singleton.return_value._search

    def test_get_failures(self, mocker):
        # Arrange
        ingestion, _ = self._ingestion(
            mocker,
            [
                {"_source": {"log_arguments": _log_arguments()}},
                {
                    "_source": {
                        "log_arguments": _log_arguments(
                            failure_type="DESERIALIZATION", offset="42"
                        )
                    }
                },
            ],
        )

        # Act
        failures = ingestion.get_failures()

        # Assert
        assert [failure.failure_type for failure in failures] == [
            "USER_DATA",
            "DESERIALIZATION",
        ]
        assert [failure.offset for failure in failures] == [41, 42]

    def test_get_failures_none(self, mocker):
        # Arrange
        ingestion, _ = self._ingestion(mocker, [])

        # Act & Assert
        assert ingestion.get_failures() == []

    def test_get_failures_skips_entries_without_arguments(self, mocker):
        # Arrange
        ingestion, _ = self._ingestion(
            mocker,
            [{"_source": {}}, {"_source": {"log_arguments": _log_arguments()}}],
        )

        # Act & Assert
        assert len(ingestion.get_failures()) == 1

    def test_get_failures_query(self, mocker):
        # Arrange
        ingestion, search = self._ingestion(mocker, [])

        # Act
        ingestion.get_failures(size=7)

        # Assert
        body = search.call_args.kwargs["body"]
        must = body["query"]["bool"]["must"]
        assert body["size"] == 7
        # failures are found by the presence of the structured field, not by log wording
        assert {"exists": {"field": "log_arguments.failure_type"}} in must
        assert {"match": {"log_arguments.feature_group_id": "119"}} in must
        assert {"match": {"log_arguments.online_ingestion_id": "5"}} in must

    def test_print_logs(self, mocker):
        # Arrange
        # the OpenSearch wrapper exposes _search; calling search raised AttributeError
        ingestion, search = self._ingestion(
            mocker, [{"_source": {"error": {"data": "some failure"}}}]
        )
        mock_print = mocker.patch("builtins.print")

        # Act
        ingestion.print_logs()

        # Assert
        assert search.call_count == 1
        mock_print.assert_called_once_with("some failure")

    def _patch_wait(self, mocker, results_after_refresh=None):
        start = datetime(2026, 1, 1)
        ticks = itertools.count()
        mock_datetime = mocker.patch("hsfs.core.online_ingestion.datetime")
        # every read of the clock is 30 seconds after the previous one
        mock_datetime.now.side_effect = lambda: (
            start + timedelta(seconds=30 * next(ticks))
        )
        mocker.patch.object(
            online_ingestion.OnlineIngestion,
            "refresh",
            autospec=True,
            side_effect=lambda self: setattr(
                self,
                "_results",
                results_after_refresh()
                if callable(results_after_refresh)
                else results_after_refresh or [],
            ),
        )
        sleeps = itertools.count(1)

        def sleep(period):
            # stands in for the user interrupting a wait that is still polling after 10 rounds
            if next(sleeps) > 10:
                raise _StillWaiting

        # Patch the module's own name for time: patching time.sleep would replace it for every thread in
        # the process, and a thread that sleeps meanwhile (Spark's, in the full suite) uses up these calls.
        mock_time = mocker.patch("hsfs.core.online_ingestion.time")
        mock_time.sleep.side_effect = sleep
        return mock_time.sleep

    def _wait(self, ingestion, options):
        """Return the warnings the wait emitted and whether it ended on its own."""
        with warnings.catch_warnings(record=True) as record:
            warnings.simplefilter("always")
            try:
                ingestion.wait_for_completion(options=options)
                ended = True
            except _StillWaiting:
                ended = False
        return [str(warning.message) for warning in record], ended

    def test_wait_for_completion_without_entry_count_warns_it_does_not_end(
        self, mocker, hopsworks
    ):
        # Arrange
        self._patch_wait(mocker)
        ingestion = online_ingestion.OnlineIngestion(id=5)

        # Act
        messages, ended = self._wait(ingestion, {"timeout": 0})

        # Assert
        assert any("5 has no entry count" in message for message in messages)
        assert not ended

    def test_wait_for_completion_without_entry_count_keeps_explicit_timeout(
        self, mocker, hopsworks
    ):
        # Arrange
        sleep = self._patch_wait(mocker)
        ingestion = online_ingestion.OnlineIngestion(id=5)

        # Act
        messages, ended = self._wait(ingestion, {"timeout": 30})

        # Assert
        assert not any("no entry count" in message for message in messages)
        assert any("Timeout of 0:00:30 was exceeded" in message for message in messages)
        assert ended
        sleep.assert_not_called()

    def test_wait_for_completion_zero_entries(self, mocker, hopsworks):
        # Arrange
        sleep = self._patch_wait(mocker)
        ingestion = online_ingestion.OnlineIngestion(id=5, num_entries=0)

        # Act
        messages, ended = self._wait(ingestion, {"timeout": 0})

        # Assert
        assert messages == []
        assert ended
        sleep.assert_not_called()

    def test_a_stall_at_the_quota_raises_with_the_usage(self, mocker, hopsworks):
        # Arrange
        hopsworks.answer = (200, _quotas(RONDB_OVER_QUOTA))
        self._patch_wait(mocker)
        ingestion = online_ingestion.OnlineIngestion(id=5, num_entries=10)

        # Act
        with pytest.raises(OnlineIngestionException) as raised:
            self._wait(ingestion, {"timeout": 0})

        # Assert
        assert str(raised.value) == (
            "Online writes paused: the project's online storage quota is reached (1.0 of 1 MB)."
        )
        assert hopsworks.paths == ["/hopsworks-api/api/project/119/quotas"]

    def test_a_stall_at_the_disk_quota_names_it_in_gb(self, mocker, hopsworks):
        # Arrange
        hopsworks.answer = (
            200,
            _quotas(dict(RONDB_UNDER_QUOTA, diskSpaceSizeGB=1, diskSpaceUsageGB=1.0)),
        )
        self._patch_wait(mocker)
        ingestion = online_ingestion.OnlineIngestion(id=5, num_entries=10)

        # Act
        with pytest.raises(OnlineIngestionException) as raised:
            self._wait(ingestion, {"timeout": 0})

        # Assert
        assert str(raised.value).endswith("(1.0 of 1 GB).")

    @pytest.mark.parametrize(
        "answer",
        [
            (200, _quotas(RONDB_UNDER_QUOTA)),
            (200, _quotas(RONDB_NO_QUOTA)),
            # a failed RonDB read leaves the section out
            (200, _quotas(None)),
            (403, {"errorCode": 200013, "errorMsg": "Client not authorized"}),
        ],
        ids=["under_quota", "no_quota", "rondb_unknown", "read_refused"],
    )
    def test_a_stall_for_another_cause_keeps_the_timeout_text(
        self, mocker, hopsworks, answer
    ):
        # Arrange
        hopsworks.answer = answer
        self._patch_wait(mocker)
        ingestion = online_ingestion.OnlineIngestion(id=5, num_entries=10)

        # Act
        messages, ended = self._wait(ingestion, {"timeout": 120})

        # Assert
        assert messages == [
            "Timeout of 0:02:00 was exceeded while waiting for online ingestion completion."
        ]
        assert ended
        # read twice, 60 s apart, however long the stall
        assert hopsworks.paths == ["/hopsworks-api/api/project/119/quotas"] * 2

    def test_a_stall_under_the_quota_at_first_read_raises_at_the_second(
        self, mocker, hopsworks
    ):
        # Arrange
        # the first answer is a stale usage, the second is past the limit
        hopsworks.queued = [
            (200, _quotas(RONDB_UNDER_QUOTA)),
            (200, _quotas(RONDB_OVER_QUOTA)),
        ]
        self._patch_wait(mocker)
        ingestion = online_ingestion.OnlineIngestion(id=5, num_entries=10)

        # Act
        with pytest.raises(OnlineIngestionException) as raised:
            self._wait(ingestion, {"timeout": 0})

        # Assert
        assert str(raised.value).startswith("Online writes paused")
        assert hopsworks.paths == ["/hopsworks-api/api/project/119/quotas"] * 2

    def test_the_default_timeout_reads_the_quotas_a_second_time_before_giving_up(
        self, mocker, hopsworks
    ):
        # Arrange
        # first read at 30 s is a stale usage; the 60 s timeout comes before the 60 s re-read is due
        hopsworks.queued = [
            (200, _quotas(RONDB_UNDER_QUOTA)),
            (200, _quotas(RONDB_OVER_QUOTA)),
        ]
        self._patch_wait(mocker)
        ingestion = online_ingestion.OnlineIngestion(id=5, num_entries=10)

        # Act
        with pytest.raises(OnlineIngestionException) as raised:
            self._wait(ingestion, {})

        # Assert
        assert str(raised.value).startswith("Online writes paused")
        assert hopsworks.paths == ["/hopsworks-api/api/project/119/quotas"] * 2

    def test_the_default_timeout_with_both_reads_under_the_quota_keeps_the_timeout_text(
        self, mocker, hopsworks
    ):
        # Arrange
        hopsworks.answer = (200, _quotas(RONDB_UNDER_QUOTA))
        self._patch_wait(mocker)
        ingestion = online_ingestion.OnlineIngestion(id=5, num_entries=10)

        # Act
        messages, ended = self._wait(ingestion, {})

        # Assert
        assert messages == [
            "Timeout of 0:01:00 was exceeded while waiting for online ingestion completion."
        ]
        assert ended
        assert hopsworks.paths == ["/hopsworks-api/api/project/119/quotas"] * 2

    def test_growing_rows_do_not_read_the_quotas(self, mocker, hopsworks):
        # Arrange
        hopsworks.answer = (200, _quotas(RONDB_OVER_QUOTA))
        rows = itertools.count(2)
        self._patch_wait(
            mocker,
            results_after_refresh=lambda: [
                OnlineIngestionResult(
                    online_ingestion_id=5, status="UPSERTED", rows=next(rows)
                )
            ],
        )
        ingestion = online_ingestion.OnlineIngestion(
            id=5,
            num_entries=1000,
            results=[{"onlineIngestionId": 5, "status": "UPSERTED", "rows": 1}],
        )

        # Act
        messages, ended = self._wait(ingestion, {"timeout": 0})

        # Assert
        # every round is 30 s on the clock and one row more, until the user stops the wait
        assert not ended
        assert hopsworks.paths == []

    def test_wait_for_completion_with_entry_count_waits_until_ingested(
        self, mocker, hopsworks
    ):
        # Arrange
        sleep = self._patch_wait(
            mocker,
            results_after_refresh=[
                OnlineIngestionResult(online_ingestion_id=5, status="UPSERTED", rows=10)
            ],
        )
        ingestion = online_ingestion.OnlineIngestion(id=5, num_entries=10)

        # Act
        messages, ended = self._wait(ingestion, {"timeout": 0})

        # Assert
        assert messages == []
        assert ended
        assert sleep.call_count == 1
