"""`hops job`: the configuration create and deploy write, what run, backfill, deploy and logs report, and waits that follow an execution."""

from __future__ import annotations

import json
from types import SimpleNamespace
from unittest import mock

import pytest
import click
from click.testing import CliRunner
from hopsworks.cli import output, session, waits
from hopsworks.cli.commands import job as job_cmd
from hopsworks.cli.main import cli
from hopsworks_common import client
from hopsworks_common.client.exceptions import RestAPIError
from hopsworks_common.core.job_api import JobApi
from hopsworks_common.execution import Execution
from hopsworks_common.job import Job

from tests.cli.conftest import FIXTURES, PENDING_REASON, execution


def _project(created: list):
    api = SimpleNamespace(
        get_configuration=lambda job_type: {
            "type": job_type,
            "environmentName": "default-env",
        },
        get_job=lambda name: None,
        create_job=lambda name, config: (
            created.append((name, config)) or SimpleNamespace(name=name)
        ),
    )
    return SimpleNamespace(get_job_api=lambda: api)


def test_create_runs_the_job_in_the_named_environment(monkeypatch):
    created: list = []
    monkeypatch.setattr(session, "get_project", lambda ctx: _project(created))
    args = [
        "job",
        "create",
        "ingest",
        "--type",
        "python",
        "--app-path",
        "Resources/a.py",
    ]
    done = CliRunner().invoke(
        cli, [*args, "--env", "helpdesk-example-env", "--args", "--docs d"]
    )
    assert done.exit_code == 0, done.output
    name, config = created[0]
    assert name == "ingest" and config["appPath"] == "Resources/a.py"
    assert config["environmentName"] == "helpdesk-example-env"
    assert config["defaultArgs"] == "--docs d"

    # Without --env the type's default stays.
    assert CliRunner().invoke(cli, args).exit_code == 0
    assert created[1][1]["environmentName"] == "default-env"


def test_logs_download_into_the_given_dir_not_the_working_directory(
    monkeypatch, tmp_path
):
    calls = []
    execution = SimpleNamespace(
        id=7,
        download_logs=lambda path=None: (
            calls.append(path) or (f"{path}/stdout.log", f"{path}/stderr.log")
        ),
    )
    job = SimpleNamespace(get_executions=lambda: [execution])
    monkeypatch.setattr(
        session,
        "get_project",
        lambda ctx: SimpleNamespace(
            get_job_api=lambda: SimpleNamespace(get_job=lambda name: job)
        ),
    )
    logs = tmp_path / "Logs" / "factory" / "churn"
    done = CliRunner().invoke(cli, ["job", "logs", "churn-train", "--dir", str(logs)])
    assert done.exit_code == 0, done.output
    assert calls == [str(logs)] and logs.is_dir()
    assert "working directory" not in done.output


def _submit_spark_job(
    mock_project, tmp_path, monkeypatch, command, kind, filename, extra, defaults
):
    """Run `hops job <command>` for the job `aggregate` against a backend whose job defaults are `defaults`.

    Returns the result, each job configuration the backend received, and the dataset API mock.
    """
    writes = []

    def send(method, path, **options):
        if method == "GET" and path[-2:] == ["jobs", "aggregate"]:
            raise _missing("aggregate")
        if method == "GET":
            assert path[-2:] == [kind.lower(), "configuration"]
            return {"type": "sparkJobConfiguration", **defaults}
        assert method == "PUT"
        assert path[-2:] == ["jobs", "aggregate"]
        cfg = json.loads(options["data"])
        writes.append(cfg)
        return {
            "id": 42,
            "name": "aggregate",
            "creationTime": 0,
            "jobType": kind,
            "creator": "operator",
            "config": cfg,
        }

    backend = SimpleNamespace(
        _project_id=7,
        _project_name="demo",
        _project_backing_name="demo",
        _send_request=send,
    )
    monkeypatch.setattr(client, "_get_instance", lambda: backend)
    monkeypatch.setattr(Job, "get_url", lambda self: "offline/job")
    mock_project.get_job_api.return_value = JobApi()
    dataset = mock_project.get_dataset_api.return_value
    remote_path = "Resources/" + filename
    dataset.upload.return_value = remote_path
    if command == "deploy":
        local = tmp_path / filename
        local.write_bytes(b"local artifact")
        target = [str(local)]
    else:
        target = ["--app-path", remote_path]
    result = CliRunner().invoke(
        cli, ["job", command, "aggregate", *target, "--type", kind, *extra]
    )
    return result, writes, dataset


@pytest.mark.parametrize("command", ["create", "deploy"])
@pytest.mark.parametrize(
    ("kind", "filename", "extra", "defaults", "main_class"),
    [
        (
            "SPARK",
            "aggregate.jar",
            ["--main-class", "com.acme.Aggregate"],
            {"mainClass": "com.acme.Default"},
            "com.acme.Aggregate",
        ),
        (
            "SPARK",
            "aggregate.jar",
            [],
            {"mainClass": "com.acme.Default"},
            "com.acme.Default",
        ),
        ("PYSPARK", "aggregate.py", [], {}, "org.apache.spark.deploy.PythonRunner"),
    ],
    ids=["given", "default", "pyspark"],
)
def test_spark_job_main_class_wire_config(
    mock_project,
    tmp_path,
    monkeypatch,
    command,
    kind,
    filename,
    extra,
    defaults,
    main_class,
):
    result, writes, _ = _submit_spark_job(
        mock_project, tmp_path, monkeypatch, command, kind, filename, extra, defaults
    )
    assert result.exit_code == 0, result.output
    (sent,) = writes
    assert sent["appPath"] == "hdfs:///Projects/demo/Resources/" + filename
    assert sent["mainClass"] == main_class


@pytest.mark.parametrize("command", ["create", "deploy"])
@pytest.mark.parametrize(
    ("kind", "filename", "extra", "defaults"),
    [
        ("SPARK", "aggregate.jar", [], {}),
        (
            "SPARK",
            "aggregate.jar",
            [],
            {"mainClass": "org.apache.spark.deploy.PythonRunner"},
        ),
        (
            "SPARK",
            "aggregate.jar",
            ["--main-class", "org.apache.spark.deploy.PythonRunner"],
            {},
        ),
        ("SPARK", "aggregate.zip", ["--main-class", "com.acme.Aggregate"], {}),
        ("SPARK", "aggregate.jar", ["--main-class", "  "], {}),
        ("PYSPARK", "aggregate.py", ["--main-class", "com.acme.Aggregate"], {}),
    ],
    ids=[
        "none",
        "python-runner-default",
        "python-runner-given",
        "not-a-jar",
        "blank",
        "pyspark-given-one",
    ],
)
def test_a_spark_job_without_a_usable_main_class_is_refused(
    mock_project, tmp_path, monkeypatch, command, kind, filename, extra, defaults
):
    result, writes, dataset = _submit_spark_job(
        mock_project, tmp_path, monkeypatch, command, kind, filename, extra, defaults
    )
    assert result.exit_code == 2, result.output
    assert "--main-class" in result.output
    assert writes == []
    dataset.mkdir.assert_not_called()
    dataset.upload.assert_not_called()


@pytest.mark.parametrize("command", ["create", "deploy"])
@pytest.mark.parametrize(
    ("kind", "filename", "extra"),
    [
        ("PYSPARK", "train.jar", ["--main-class", "com.acme.Train"]),
        ("PYSPARK", "train.jar", []),
        ("SPARK", "train.py", []),
    ],
    ids=["pyspark-jar-with-a-class", "pyspark-jar", "spark-script"],
)
def test_a_spark_job_of_the_other_spark_type_is_refused(
    mock_project, tmp_path, monkeypatch, command, kind, filename, extra
):
    """The backend takes the type from the entry class, so it would record the other type."""
    result, writes, dataset = _submit_spark_job(
        mock_project, tmp_path, monkeypatch, command, kind, filename, extra, {}
    )
    assert result.exit_code == 2, result.output
    assert (
        "A PYSPARK application is a .py or .ipynb file, and a SPARK one a .jar file."
    ) in result.output
    assert writes == []
    dataset.upload.assert_not_called()


def _materialization_job(mock_project, last_status: str) -> Job:
    """A materialization job whose last execution ended in `last_status`, and whose next one is 16."""
    job = Job(1, "events_offline_fg_materialization", 0, {}, "PYTHON", "user")
    last = SimpleNamespace(final_status=last_status)
    job._job_api.last_execution = mock.Mock(return_value=[last])
    job.get_url = lambda: "offline/job"
    execution = SimpleNamespace(
        id=16,
        state="RUNNING",
        final_status="UNDEFINED",
        submission_time=0,
        duration=0,
        resources=None,
        get_url=lambda: "offline/execution/16",
    )
    job._execution_api._start = mock.Mock(return_value=execution)
    mock_project.get_job_api.return_value.get_job.return_value = job
    return job


# The arguments after the job name: run takes none, backfill a window.
SUBMISSIONS = {
    "run": [],
    "backfill": ["--start-time", "2026-03-01", "--end-time", "2026-03-02", "--no-wait"],
}


@pytest.mark.parametrize("command", SUBMISSIONS)
def test_materialization_json_submission_result(mock_project, command):
    job = _materialization_job(mock_project, "SUCCEEDED")
    result = CliRunner().invoke(
        cli, ["job", command, job.name, "--json", *SUBMISSIONS[command]]
    )
    assert result.exit_code == 0, (result.exception, result.output)
    job._execution_api._start.assert_called_once()
    assert json.loads(result.stdout)["id"] == 16
    assert "Launching job" in result.stderr


@pytest.mark.parametrize("command", SUBMISSIONS)
def test_materialization_with_an_active_execution_starts_none(mock_project, command):
    job = _materialization_job(mock_project, "UNDEFINED")
    result = CliRunner().invoke(
        cli, ["job", command, job.name, "--json", *SUBMISSIONS[command]]
    )
    assert result.exit_code == 1
    job._execution_api._start.assert_not_called()
    assert "no new execution" in result.stderr
    assert result.stdout == ""


def test_deploy_run_returns_one_json_execution(mock_project):
    job_api = mock_project.get_job_api.return_value
    job_api.get_configuration.return_value = {"type": "pythonJobConfiguration"}
    job = mock.Mock(id=3)
    job.name = "daily"

    def create(**kwargs):
        print("Job created successfully")
        return job

    job_api.create_job.side_effect = create

    def run(**kwargs):
        print("Job started successfully")
        return SimpleNamespace(id=9, state="RUNNING")

    job.run.side_effect = run
    result = CliRunner().invoke(
        cli, ["--json", "job", "deploy", "daily", "Resources/daily.py", "--run"]
    )
    assert result.exit_code == 0, result.output
    assert json.loads(result.stdout)["id"] == 9
    assert "Job created" in result.stderr
    assert "Job started" in result.stderr
    job.run.assert_called_once()


def test_kube_reason_names_why_a_pod_is_not_scheduled(unschedulable):
    assert waits.kube_reason(unschedulable) == PENDING_REASON


def test_kube_reason_is_the_newest_warning_event(unschedulable):
    pod = unschedulable["job"]["pods"]["items"][0]
    older = {**pod["events"]["items"][0], "age": "3m", "message": "0/6 nodes: older"}
    pod["events"]["items"].insert(0, older)
    assert waits.kube_reason(unschedulable) == PENDING_REASON


def test_kube_reason_falls_back_to_the_condition_of_a_pod_not_ready(unschedulable):
    unschedulable["job"]["pods"]["items"][0]["events"] = {"items": []}
    assert waits.kube_reason(unschedulable) == PENDING_REASON.removeprefix(
        "FailedScheduling: "
    )


def test_kube_reason_keeps_a_message_that_names_its_reason(unschedulable):
    event = {"type": "Warning", "reason": "BackOff", "message": "BackOff pulling image"}
    unschedulable["job"]["pods"]["items"][0]["events"] = {"items": [event]}
    assert waits.kube_reason(unschedulable) == "BackOff pulling image"


def test_kube_reason_without_a_reason():
    assert waits.kube_reason(None) is None
    assert waits.kube_reason({}) is None
    # A Python job's execution once its pod is gone, and a Python App's execution.
    assert waits.kube_reason(execution("get_python_failed")["kubeMonitor"]) is None
    assert waits.kube_reason(execution("get_app_running")["kubeMonitor"]) is None


# The backend's answer to an expansion it does not know, as captured.
NOT_FOUND = {
    "errorCode": 120004,
    "usrMsg": "HTTP 404 Not Found",
    "errorMsg": "Web application exception occurred",
}


def _rest_error(status: int, body: dict) -> RestAPIError:
    response = mock.Mock(status_code=status, reason="", content=b"")
    response.json.return_value = body
    return RestAPIError("https://h/hopsworks-api/api/project", response)


STDOUT = execution("get_python_failed")["stdoutPath"]
STDERR = execution("get_python_failed")["stderrPath"]


# Each state as the backend sends it: the captured execution in that state, or for a state
# with no capture, the closest capture with the state and final status the backend writes.
_BODIES = {
    "FINISHED": lambda: execution("get_python_finished"),
    "FAILED": lambda: execution("get_python_failed"),
    "KILLED": lambda: execution("get_app_killed"),
    # KubeJobsMonitor.updateFailedState: the state, with final status FAILED.
    "QUEUE_TIMEOUT": lambda: {
        **execution("get_python_failed"),
        "state": "QUEUE_TIMEOUT",
    },
}


def _body(state):
    """The execution body for `state`, or for a Spark `(state, finalStatus)` pair."""
    if isinstance(state, tuple):
        state, final_status = state
        return {
            **execution("get_spark_finished"),
            "state": state,
            "finalStatus": final_status,
        }
    body = _BODIES.get(
        state, lambda: {**execution("get_python_running"), "state": state}
    )
    return body()


@pytest.fixture(autouse=True)
def fixed_poll_interval(monkeypatch):
    """The waits below count their seconds at the fixed interval; the interval rule and the job wait's use of it are in test_waits.py."""
    monkeypatch.setattr(job_cmd, "_POLL_SHORTEST_SECONDS", None)


def _wait(
    mock_project,
    states,
    *args,
    monitor=None,
    job_type="PYTHON",
    command="run",
):
    """Run `hops job run etl --wait` while the backend reports `states`, one per poll.

    Only the HTTP boundary is fake: each GET of the execution answers the body the backend
    sends in the next state. Returns the result, the expansion each GET asked for, and the
    execution the run returned.
    """
    started = mock.MagicMock(id=7)
    job = mock_project.get_job_api.return_value.get_job.return_value
    job.name, job.job_type = "etl", job_type
    job.run.return_value = started
    job.get_executions.return_value = [started]
    polls = iter(states)
    expands = []
    last = [None]

    def send(method, path, query_params=None, headers=None):
        # The SDK's await_termination reads the execution too, with headers; only the
        # CLI's own polls are recorded.
        if headers is None:
            expands.append((query_params or {}).get("expand"))
            if expands[-1] not in (None, "kube_monitor"):
                raise _rest_error(404, NOT_FOUND)
        # The SDK's own wait polls on: the last state holds.
        last[0] = next(polls, last[0])
        body = {**_body(last[0]), "id": 7}
        body["kubeMonitor"] = (monitor or {"job": {}}) if expands[-1] else {}
        return body

    fake = mock.MagicMock(_project_id=119)
    fake._send_request.side_effect = send
    with mock.patch("hopsworks_common.client._get_instance", return_value=fake):
        verb = ["run", "etl", "--wait"] if command == "run" else [command, "etl"]
        result = CliRunner().invoke(cli, ["job", *verb, *args])
    return result, expands, started


def test_a_wait_prints_each_state_once_with_the_pod_reason(
    mock_project, hopsfs, clock, unschedulable
):
    result, expands, started = _wait(
        mock_project,
        ["INITIALIZING", "QUEUED", "QUEUED", "RUNNING", "RUNNING", "FINISHED"],
        monitor=unschedulable,
    )
    assert result.exit_code == 0, result.output
    lines = [line for line in result.output.splitlines() if "execution #7:" in line]
    assert lines == [
        f"etl: execution #7: INITIALIZING: {PENDING_REASON} (0 s)",
        f"etl: execution #7: QUEUED: {PENDING_REASON} (3 s)",
        "etl: execution #7: RUNNING (9 s)",
        "etl: execution #7: FINISHED (15 s)",
    ]
    # The pod's reasons are asked for only while the execution waits for its pod.
    assert expands == [*["kube_monitor"] * 4, None, None]


def test_a_wait_sees_a_short_job_end_within_half_a_second(
    mock_project, hopsfs, clock, monkeypatch
):
    monkeypatch.setattr(job_cmd, "_POLL_SHORTEST_SECONDS", 0.5)
    result, expands, _ = _wait(mock_project, ["RUNNING", "FAILED"])
    assert result.exit_code == 1
    assert len(expands) == 2
    assert clock.now == 0.5


def test_a_wait_stuck_before_running_names_the_state_and_leaves_it(
    mock_project, hopsfs, clock, unschedulable
):
    result, _, started = _wait(
        mock_project, ["QUEUED"] * 30, "--start-timeout", "60", monitor=unschedulable
    )
    assert result.exit_code == 1
    assert (
        f"etl: execution #7 still QUEUED after 60 s: {PENDING_REASON.rstrip('.')}. "
        "The execution is left as is" in result.output
    )
    started.stop.assert_not_called()


def test_the_start_timeout_ends_once_the_execution_runs(mock_project, hopsfs, clock):
    result, _, _ = _wait(
        mock_project, ["QUEUED", *["RUNNING"] * 30, "FINISHED"], "--start-timeout", "10"
    )
    assert result.exit_code == 0, result.output
    assert "etl: execution #7: FINISHED (93 s)" in result.output


def test_a_spark_job_that_failed_to_start_fails_at_once(mock_project, hopsfs, clock):
    # YarnJob sets INITIALIZATION_FAILED alone; the final status stays UNDEFINED.
    spark = execution("get_spark_finished")
    for path in (spark["stdoutPath"], spark["stderrPath"]):
        hopsfs.files[path] = ("", 1)
    result, expands, _ = _wait(
        mock_project,
        [("INITIALIZING", "UNDEFINED"), ("INITIALIZATION_FAILED", "UNDEFINED")],
        job_type="SPARK",
    )
    assert result.exit_code == 1
    assert len(expands) == 2
    assert clock.now == 3
    assert "etl: execution #7: INITIALIZATION_FAILED (3 s)" in result.output
    assert "etl: execution #7 INITIALIZATION_FAILED. Full logs" in result.output
    assert "final status is still" not in result.output


def test_a_queue_timeout_ends_the_wait_at_once_and_is_named(
    mock_project, hopsfs, clock
):
    result, expands, _ = _wait(mock_project, ["QUEUED", "QUEUE_TIMEOUT"])
    assert result.exit_code == 1
    assert len(expands) == 2
    assert "etl: execution #7: QUEUE_TIMEOUT (3 s)" in result.output
    assert "etl: execution #7 QUEUE_TIMEOUT. Full logs" in result.output
    assert "left as is" not in result.output


def test_a_python_job_that_never_ran_keeps_the_last_reason(
    mock_project, hopsfs, clock, unschedulable
):
    result, _, _ = _wait(
        mock_project, ["QUEUED", "QUEUE_TIMEOUT"], monitor=unschedulable
    )
    assert result.exit_code == 1
    assert f"QUEUED: {PENDING_REASON}" in result.output
    assert (
        f"etl: execution #7 QUEUE_TIMEOUT: {PENDING_REASON.rstrip('.')}. Full logs"
        in result.output
    )


def test_a_failed_execution_without_stdout_reports_at_once(mock_project, hopsfs, clock):
    # The pod was killed before it wrote stdout.log.
    hopsfs.files[STDERR] = ("Traceback\nMemoryError\n", 1)
    result, _, started = _wait(mock_project, ["RUNNING", "FAILED"])
    assert result.exit_code == 1
    assert clock.now == 3
    assert "=== stderr, last 50 lines ===\nTraceback\nMemoryError" in result.output
    assert "(no stdout.log)" in result.output
    assert "etl: execution #7 FAILED. Full logs" in result.output


# Python and Docker write their logs before the final state, Spark and Ray set it after them.
@pytest.mark.parametrize("job_type", ["PYTHON", "DOCKER", "SPARK", "PYSPARK", "RAY"])
def test_a_job_whose_logs_are_known_at_its_final_state_reports_at_once(
    mock_project, hopsfs, clock, job_type
):
    result, expands, _ = _wait(mock_project, ["RUNNING", "FAILED"], job_type=job_type)
    assert result.exit_code == 1
    assert len(expands) == 2
    assert clock.now == 3
    assert hopsfs.checks == {STDOUT: 1, STDERR: 1}
    assert "(no stdout.log)\n(no stderr.log)" in result.output


def test_other_jobs_keep_the_sdk_wait_for_their_logs_for_what_is_left(
    mock_project, hopsfs, clock
):
    # Multi-table ingestion merges its logs after the final state.
    hopsfs.files[STDOUT] = ("written after the final state\n", 2)
    hopsfs.files[STDERR] = ("Traceback\n", 1)
    left = []
    original = Execution.await_termination

    def await_termination(self, timeout=None):
        left.append(timeout)
        return original(self, timeout)

    with mock.patch.object(Execution, "await_termination", await_termination):
        result, _, _ = _wait(
            mock_project,
            ["RUNNING", "FAILED"],
            "--timeout",
            "100",
            job_type="INGESTION",
            command="wait",
        )
    assert result.exit_code == 1
    assert left == [97.0]
    assert clock.now > 3
    assert "written after the final state" in result.output


def test_a_spark_wait_ends_once_its_final_status_is_known(mock_project, hopsfs, clock):
    # YARN writes the state and the final status apart; either may land first.
    result, expands, _ = _wait(
        mock_project,
        [
            ("RUNNING", "UNDEFINED"),
            ("FINISHED", "UNDEFINED"),
            ("FINISHED", "SUCCEEDED"),
        ],
        job_type="SPARK",
    )
    assert result.exit_code == 0, result.output
    assert "etl: execution #7: FINISHED (3 s)" in result.output
    assert "execution #7 SUCCEEDED" in result.output

    # Spark sets the final status before it aggregates the logs: only the final state ends it.
    start = clock.now
    result, expands, _ = _wait(
        mock_project,
        [
            ("RUNNING", "UNDEFINED"),
            ("AGGREGATING_LOGS", "FAILED"),
            ("FAILED", "FAILED"),
        ],
        job_type="SPARK",
    )
    assert result.exit_code == 1
    assert len(expands) >= 3
    # The SDK's wait ends with the final state, though the backend wrote no log.
    assert clock.now - start == 6
    assert "etl: execution #7: AGGREGATING_LOGS (3 s)" in result.output
    assert "etl: execution #7 FAILED" in result.output


def test_a_spark_final_status_that_never_comes_is_named(mock_project, hopsfs, clock):
    result, _, _ = _wait(
        mock_project,
        [("RUNNING", "UNDEFINED"), *[("FINISHED", "UNDEFINED")] * 30],
        job_type="SPARK",
    )
    assert result.exit_code == 1
    assert (
        "etl: execution #7 FINISHED, but its final status is still UNDEFINED after 33 s."
        in result.output
    )


def test_a_failure_after_the_pod_ran_is_not_blamed_on_its_scheduling(
    mock_project, hopsfs, clock, unschedulable
):
    hopsfs.files[STDERR] = ("Traceback\nZeroDivisionError: division by zero\n", 1)
    result, _, _ = _wait(
        mock_project, ["QUEUED", "RUNNING", "FAILED"], monitor=unschedulable
    )
    assert result.exit_code == 1
    assert f"QUEUED: {PENDING_REASON}" in result.output
    assert "etl: execution #7 FAILED. Full logs" in result.output
    error = result.output[result.output.index("Error:") :]
    assert "FailedScheduling" not in error


def test_a_failed_execution_names_the_oom_kill_the_backend_recorded(
    mock_project, hopsfs, clock
):
    # The backend's summary heads stderr.log, above more container log lines than the tail shows.
    summary = (FIXTURES / "stderr_oomkilled.txt").read_text()
    rows = "".join(f"row {n}\n" for n in range(2 * job_cmd.LOG_TAIL))
    hopsfs.files[STDERR] = (summary + rows, 1)
    result, _, _ = _wait(mock_project, ["RUNNING", "FAILED"])
    assert result.exit_code == 1
    assert "etl: execution #7 FAILED: OOMKilled (exit code 137). Full logs" in (
        result.output
    )


def test_a_failed_execution_names_a_container_that_never_started(
    mock_project, hopsfs, clock
):
    # KubeJobsMonitor's line after a container-waiting timeout.
    line = 'Job failed with: ErrImagePull - pull access denied for "etl:1"\n'
    hopsfs.files[STDERR] = (line, 1)
    result, _, _ = _wait(mock_project, ["RUNNING", "FAILED"])
    assert (
        'etl: execution #7 FAILED: ErrImagePull: pull access denied for "etl:1". Full'
        in result.output
    )


def test_a_failed_execution_without_the_backend_summary_names_only_its_state(
    mock_project, hopsfs, clock
):
    hopsfs.files[STDERR] = ("Traceback\nValueError: bad row\n", 1)
    result, _, _ = _wait(mock_project, ["RUNNING", "FAILED"])
    assert "etl: execution #7 FAILED. Full logs" in result.output


def test_a_failed_execution_gives_the_egress_line_as_its_reason(
    mock_project, hopsfs, clock
):
    # The dlt job prints the line last, after the vendor's traceback.
    line = (
        "Egress from project demo to port 5432/TCP is closed. Ask for it: https://h/x."
    )
    hopsfs.files[STDERR] = (
        f"Traceback\npsycopg2.OperationalError: Connection refused\nhopsworks egress: {line}\n",
        1,
    )
    result, _, _ = _wait(mock_project, ["RUNNING", "FAILED"])
    assert result.exit_code == 1
    assert f"etl: execution #7 FAILED: {line[:-1]}. Full logs" in result.output


def test_a_failed_execution_ignores_text_that_only_holds_the_egress_prefix(
    mock_project, hopsfs, clock
):
    hopsfs.files[STDERR] = ("log: hopsworks egress: not at the start\n", 1)
    result, _, _ = _wait(mock_project, ["RUNNING", "FAILED"])
    assert "etl: execution #7 FAILED. Full logs" in result.output


def test_execution_json_falls_back_when_the_backend_has_no_kube_monitor():
    fake = mock.MagicMock(_project_id=7)
    fake._send_request.side_effect = [
        _rest_error(404, NOT_FOUND),
        {"state": "FINISHED"},
    ]
    with mock.patch("hopsworks_common.client._get_instance", return_value=fake):
        assert job_cmd._execution_json("train", 3, kube=True) == {"state": "FINISHED"}
    first, second = fake._send_request.call_args_list
    assert first.kwargs == {"query_params": {"expand": "kube_monitor"}}
    assert second.args == ("GET", ["project", 7, "jobs", "train", "executions", 3])
    assert second.kwargs == {}


def test_execution_json_lets_any_other_error_through():
    fake = mock.MagicMock(_project_id=7)
    fake._send_request.side_effect = [_rest_error(500, {"errorMsg": "boom"})]
    with (
        mock.patch("hopsworks_common.client._get_instance", return_value=fake),
        pytest.raises(RestAPIError),
    ):
        job_cmd._execution_json("train", 3, kube=True)


def _missing(name):
    # What the backend answers for a job that does not exist: JOB_NOT_FOUND, a 404.
    from unittest import mock

    from hopsworks_common.client.exceptions import RestAPIError

    response = mock.MagicMock(status_code=404, reason="Not Found", content=b"{}")
    response.json.return_value = {"errorCode": 130009, "errorMsg": "Job not found."}
    raise RestAPIError(f"https://host/jobs/{name}", response)


def _deploy_project(created: list, existing: str | None):
    api = SimpleNamespace(
        get_configuration=lambda job_type: {"type": job_type},
        create_job=lambda name, config: (
            created.append((name, config)) or SimpleNamespace(name=name)
        ),
        get_job=lambda name: (
            SimpleNamespace(name=name) if name == existing else _missing(name)
        ),
    )
    return SimpleNamespace(get_job_api=lambda: api)


def test_deploy_new_refuses_a_job_that_exists(monkeypatch):
    created: list = []
    monkeypatch.setattr(
        session, "get_project", lambda ctx: _deploy_project(created, "churn-train")
    )
    args = [
        "job",
        "deploy",
        "churn-train",
        "Resources/jobs/churn-train/train.py",
        "--new",
    ]
    result = CliRunner().invoke(cli, args)
    assert result.exit_code != 0
    assert "churn-train" in result.output and "already exists" in result.output
    assert created == []


def test_deploy_new_creates_a_job_that_does_not_exist(monkeypatch):
    created: list = []
    monkeypatch.setattr(
        session, "get_project", lambda ctx: _deploy_project(created, None)
    )
    args = [
        "job",
        "deploy",
        "churn-train",
        "Resources/jobs/churn-train/train.py",
        "--new",
    ]
    result = CliRunner().invoke(cli, args)
    assert result.exit_code == 0, result.output
    assert [name for name, _ in created] == ["churn-train"]


def test_deploy_without_new_updates_a_job_that_exists(monkeypatch):
    created: list = []
    monkeypatch.setattr(
        session, "get_project", lambda ctx: _deploy_project(created, "churn-train")
    )
    result = CliRunner().invoke(
        cli, ["job", "deploy", "churn-train", "Resources/jobs/churn-train/train.py"]
    )
    assert result.exit_code == 0, result.output
    assert [name for name, _ in created] == ["churn-train"]


def _resources_project(created: list, stored=None, lookup_error=None):
    def get_job(name):
        if lookup_error is not None:
            raise lookup_error
        return stored

    api = SimpleNamespace(
        get_configuration=lambda job_type: {
            "type": "pythonJobConfiguration",
            "resourceConfig": {"cores": 0.5, "memory": 2048, "gpus": 0},
        },
        get_job=get_job,
        create_job=lambda name, config: (
            created.append((name, config)) or SimpleNamespace(name=name)
        ),
    )
    return SimpleNamespace(get_job_api=lambda: api)


def _not_found():
    error = Exception("job not found")
    error.response = SimpleNamespace(status_code=404)
    return error


def test_create_sets_the_resources_given_and_keeps_the_other_defaults(monkeypatch):
    created: list = []
    project = _resources_project(created)
    monkeypatch.setattr(session, "get_project", lambda ctx: project)
    done = CliRunner().invoke(
        cli,
        [
            "job",
            "create",
            "train",
            "--type",
            "python",
            "--app-path",
            "Resources/a.py",
            "--resources",
            '{"resourceConfig": {"cores": 2, "memory": 8192}}',
        ],
    )
    assert done.exit_code == 0, done.output
    assert created[0][1]["resourceConfig"] == {"cores": 2, "memory": 8192, "gpus": 0}


def test_create_refuses_resources_that_are_not_a_json_object(monkeypatch):
    created: list = []
    project = _resources_project(created)
    monkeypatch.setattr(session, "get_project", lambda ctx: project)
    args = ["job", "create", "t", "--type", "python", "--app-path", "Resources/a.py"]
    for bad, says in (
        ("{cores: 2}", "--resources is not valid JSON"),
        ("[1, 2]", "--resources must be a JSON object"),
    ):
        done = CliRunner().invoke(cli, [*args, "--resources", bad])
        assert done.exit_code == 2, done.output
        assert says in done.output
    assert created == []


def test_redeploy_keeps_the_stored_configuration(monkeypatch):
    created: list = []
    stored = SimpleNamespace(
        job_type="PYTHON",
        config={
            "type": "pythonJobConfiguration",
            "appPath": "Resources/old.py",
            "resourceConfig": {"cores": 4, "memory": 16384, "gpus": 0},
            "defaultArgs": "--day 1",
        },
    )
    project = _resources_project(created, stored=stored)
    monkeypatch.setattr(session, "get_project", lambda ctx: project)
    done = CliRunner().invoke(cli, ["job", "deploy", "train", "Resources/new.py"])
    assert done.exit_code == 0, done.output
    config = created[0][1]
    assert config["appPath"] == "Resources/new.py"
    assert config["resourceConfig"] == {"cores": 4, "memory": 16384, "gpus": 0}
    assert config["defaultArgs"] == "--day 1"


def test_redeploy_changes_only_the_resources_given(monkeypatch):
    created: list = []
    stored = SimpleNamespace(
        job_type="PYTHON",
        config={"resourceConfig": {"cores": 4, "memory": 16384, "gpus": 0}},
    )
    project = _resources_project(created, stored=stored)
    monkeypatch.setattr(session, "get_project", lambda ctx: project)
    done = CliRunner().invoke(
        cli,
        [
            "job",
            "deploy",
            "train",
            "Resources/a.py",
            "--resources",
            '{"resourceConfig": {"memory": 32768}}',
        ],
    )
    assert done.exit_code == 0, done.output
    assert created[0][1]["resourceConfig"] == {"cores": 4, "memory": 32768, "gpus": 0}


def test_deploy_of_a_new_job_or_another_type_starts_from_the_default(monkeypatch):
    for stored, error in (
        (None, _not_found()),
        (SimpleNamespace(job_type="PYSPARK", config={"appPath": "x"}), None),
    ):
        created: list = []
        project = _resources_project(created, stored=stored, lookup_error=error)
        monkeypatch.setattr(session, "get_project", lambda ctx, p=project: p)
        done = CliRunner().invoke(cli, ["job", "deploy", "train", "Resources/a.py"])
        assert done.exit_code == 0, done.output
        assert created[0][1]["resourceConfig"] == {
            "cores": 0.5,
            "memory": 2048,
            "gpus": 0,
        }
        assert created[0][1]["type"] == "pythonJobConfiguration"


def test_deploy_stops_when_the_job_cannot_be_read(monkeypatch):
    created: list = []
    error = Exception("server error")
    error.response = SimpleNamespace(status_code=500)
    project = _resources_project(created, lookup_error=error)
    monkeypatch.setattr(session, "get_project", lambda ctx: project)
    done = CliRunner().invoke(cli, ["job", "deploy", "train", "Resources/a.py"])
    assert done.exit_code != 0
    assert "Could not read job 'train'" in done.output
    assert created == []


def _ended_job(mock_project, schedule):
    from hopsworks_common.job_schedule import JobSchedule

    job = mock_project.get_job_api.return_value.get_job.return_value
    job.name = "green-line-departure-history"
    job.job_schedule = (
        JobSchedule(
            start_date_time=1796385600000,
            cron_expression="0 */5 * ? * * *",
            enabled=True,
            next_execution_date_time=1796392800000,
        )
        if schedule
        else None
    )
    ended = SimpleNamespace(id=41, state="FINISHED")
    job.get_executions.return_value = [ended]
    return job, ended


def test_a_wait_on_an_ended_run_reports_it_and_names_the_next_fire(mock_project):
    job, ended = _ended_job(mock_project, schedule=True)
    ended.final_status = "SUCCEEDED"
    with mock.patch.object(job_cmd, "_await", return_value=ended) as awaited:
        result = CliRunner().invoke(
            cli, ["job", "wait", "green-line-departure-history", "--timeout", "840"]
        )
    assert result.exit_code == 0, result.output
    assert "Error" not in result.output
    assert (
        "No run of green-line-departure-history is in progress (last run #41 FINISHED); "
        "next scheduled run at 2026-12-04 14:00 UTC" in result.output
    )
    assert "execution #41 SUCCEEDED" in result.output
    awaited.assert_called_once()


def test_a_wait_on_a_failed_ended_run_still_fails_and_names_the_next_fire(
    mock_project,
):
    job, ended = _ended_job(mock_project, schedule=True)
    ended.state = "FAILED"
    with mock.patch.object(
        job_cmd,
        "_await",
        side_effect=click.ClickException("green-line-departure-history failed: last log lines"),
    ):
        result = CliRunner().invoke(cli, ["job", "wait", "green-line-departure-history"])
    assert result.exit_code == 1
    assert "(last run #41 FAILED); next scheduled run at 2026-12-04 14:00 UTC" in result.output
    assert "failed: last log lines" in result.output


def test_a_wait_on_a_job_that_never_ran_says_so(mock_project):
    job, _ = _ended_job(mock_project, schedule=False)
    job.get_executions.return_value = []
    result = CliRunner().invoke(cli, ["job", "wait", "green-line-departure-history"])
    assert result.exit_code == 1
    assert (
        "No run of green-line-departure-history is in progress; it has no active schedule."
        in result.output
    )


def test_a_wait_on_a_named_execution_still_reports_an_ended_run(mock_project):
    job, ended = _ended_job(mock_project, schedule=True)
    with mock.patch.object(job_cmd, "_await", return_value=ended) as awaited, mock.patch.object(
        job_cmd, "_report_run"
    ):
        result = CliRunner().invoke(
            cli, ["job", "wait", "green-line-departure-history", "--execution", "41"]
        )
    assert result.exit_code == 0, result.output
    awaited.assert_called_once()


def _refused(
    code: int,
    retry_after: str | None,
    message: str = "Platform class parse is starting jobs at its maximum rate; job pptx_pages_parse was not started",
) -> RestAPIError:
    import json

    import requests

    response = requests.Response()
    response.status_code = 429
    response.reason = "Too Many Requests"
    if retry_after is not None:
        response.headers["Retry-After"] = retry_after
    response._content = json.dumps(
        {
            "errorCode": code,
            "errorMsg": message,
        }
    ).encode()
    return RestAPIError("http://hopsworks/jobs/pptx_pages_parse/executions", response)


def _answering(answers):
    answers = iter(answers)

    def run(await_termination, **kwargs):
        answer = next(answers)
        if isinstance(answer, Exception):
            raise answer
        return answer

    return SimpleNamespace(name="pptx_pages_parse", run=run)


def test_a_start_refused_at_the_platform_class_rate_waits_and_starts(monkeypatch):
    # Prod 2026-12-04 (papercut 22): two 130111 refusals with Retry-After ended the
    # agent's `hops job run`; the same start went through 80 s later.
    monkeypatch.setattr(job_cmd, "_report_run", lambda *a, **k: None)
    slept = []
    job = _answering([_refused(130111, "2"), _refused(130111, "1"), "execution"])
    assert (
        job_cmd._run(
            job,
            "pptx_pages_parse",
            False,
            "run",
            sleep=slept.append,
            jitter=lambda: 0.5,
        )
        == "execution"
    )
    assert slept == [2.5, 1.5]


@pytest.mark.parametrize("retry_after", ["31", None, "soon"])
def test_a_start_refused_with_a_long_or_unreadable_retry_after_is_not_resent(
    retry_after,
):
    slept = []
    job = _answering([_refused(130111, retry_after)])
    with pytest.raises(click.ClickException, match="maximum rate"):
        job_cmd._run(job, "pptx_pages_parse", False, "run", sleep=slept.append)
    assert slept == []


def test_a_quota_busy_start_and_a_caller_that_resends_itself_are_not_resent():
    slept = []
    with pytest.raises(click.ClickException):
        job_cmd._run(
            _answering([_refused(150138, "5")]), "j", False, "run", sleep=slept.append
        )
    with pytest.raises(click.ClickException):
        job_cmd._run(
            _answering([_refused(130111, "5")]),
            "j",
            False,
            "run",
            resend=False,
            sleep=slept.append,
        )
    assert slept == []


def test_a_start_stops_resending_at_its_budget():
    from hopsworks.cli.commands import embed

    slept = []
    job = _answering([_refused(130111, "1") for _ in range(embed.START_SENDS)])
    with pytest.raises(click.ClickException, match="maximum rate"):
        job_cmd._run(job, "j", False, "run", sleep=slept.append, jitter=lambda: 0)
    assert slept == [1] * (embed.START_SENDS - 1)


@pytest.mark.parametrize(
    ("code", "retry_after", "message", "said"),
    [
        (
            130111,
            "31",
            "Platform class parse is starting jobs at its maximum rate; job pptx_pages_parse was not started",
            "Platform class parse is starting jobs at its maximum rate; job pptx_pages_parse was not started; "
            "nothing was started; run it again after 31 s",
        ),
        (
            130112,
            "60",
            "Platform class parse has 8 executions in flight, its maximum is 8",
            "Platform class parse has 8 executions in flight, its maximum is 8; "
            "nothing was started; run it again once one of them ends (about 60 s)",
        ),
        (
            130113,
            None,
            "The creator of job pptx_pages_parse has 2 executions of platform class parse in flight, the maximum is 2",
            "The creator of job pptx_pages_parse has 2 executions of platform class parse in flight, the maximum is 2; "
            "nothing was started; run it again once one of them ends",
        ),
        (
            150138,
            "5",
            "The project is starting another workload. Retry in a moment.",
            "The project is starting another workload. Retry in a moment; nothing was started; run it again after 5 s",
        ),
    ],
)
def test_a_start_the_cli_gives_up_on_names_its_cause_and_when_to_run_again(
    code, retry_after, message, said
):
    # Papercut 22: a bare refusal led the agent to tell the user to ask an administrator.
    job = _answering([_refused(code, retry_after, message)])
    with pytest.raises(click.ClickException) as refused:
        job_cmd._run(job, "pptx_pages_parse", False, "run", sleep=lambda s: None)
    assert refused.value.message == said
    assert "admin" not in refused.value.message.lower()


def test_a_resend_says_the_platform_s_own_cause(monkeypatch):
    said = []
    monkeypatch.setattr(job_cmd, "_report_run", lambda *a, **k: None)
    monkeypatch.setattr(output, "info", lambda fmt, *args: said.append(fmt % args))
    job = _answering(
        [
            _refused(130111, "1", "Platform class parse could not take its start slot"),
            "execution",
        ]
    )
    job_cmd._run(
        job, "pptx_pages_parse", False, "run", sleep=lambda s: None, jitter=lambda: 0
    )
    assert said == ["Platform class parse could not take its start slot; waiting 1 s"]


def _runs_out_of_id_order(mock_project):
    # Prod 2026-12-07: RonDB gave the new run of sheets-load-cashin a lower id than the failed one before it.
    job = mock_project.get_job_api.return_value.get_job.return_value
    job.job_schedule = None
    failed = SimpleNamespace(
        id=7792, state="FAILED", final_status="FAILED", submission_time="2026-12-07T08:58:51.000Z"
    )
    started = SimpleNamespace(
        id=6666, state="INITIALIZING", final_status="UNDEFINED", submission_time="2026-12-07T09:47:59.000Z"
    )
    older = SimpleNamespace(
        id=7487, state="FINISHED", final_status="SUCCEEDED", submission_time="2026-12-03T10:55:33.000Z"
    )
    job.get_executions.return_value = [failed, older, started]
    return job, started


def test_a_wait_follows_the_last_submitted_run_not_the_highest_id(mock_project):
    _, started = _runs_out_of_id_order(mock_project)
    with mock.patch.object(job_cmd, "_await", return_value=started) as awaited, mock.patch.object(
        job_cmd, "_report_run"
    ):
        result = CliRunner().invoke(cli, ["job", "wait", "sheets-load-cashin"])
    assert result.exit_code == 0, result.output
    assert awaited.call_args.args[2] is started
    assert "#7792" not in result.output


def test_history_lists_runs_by_submission_time(mock_project):
    _runs_out_of_id_order(mock_project)
    result = CliRunner().invoke(cli, ["job", "history", "sheets-load-cashin"])
    assert result.exit_code == 0, result.output
    rows = [line.split()[0] for line in result.output.splitlines() if line[:1].isdigit()]
    assert rows == ["6666", "7792", "7487"]


def test_history_orders_a_naive_and_an_aware_submission_time_together():
    from datetime import datetime, timezone

    naive = SimpleNamespace(id=1, submission_time=datetime(2026, 12, 3, 10, 0))
    aware = SimpleNamespace(
        id=2, submission_time=datetime(2026, 12, 3, 11, 0, tzinfo=timezone.utc)
    )
    assert job_cmd._newest_first([naive, aware]) == [aware, naive]
    assert job_cmd._newest_first([aware, naive]) == [aware, naive]


def test_logs_stderr_prints_the_stderr_log_alone(monkeypatch, tmp_path):
    def download_logs(path=None):
        (tmp_path / "stdout.log").write_text("rows: 12\n")
        (tmp_path / "stderr.log").write_text("Traceback\nKeyError: 'MRR'\n")
        return str(tmp_path / "stdout.log"), str(tmp_path / "stderr.log")

    execution = SimpleNamespace(id=7792, state="FAILED", download_logs=download_logs)
    job = SimpleNamespace(get_executions=lambda: [execution])
    monkeypatch.setattr(
        session,
        "get_project",
        lambda ctx: SimpleNamespace(
            get_job_api=lambda: SimpleNamespace(get_job=lambda name: job)
        ),
    )
    result = CliRunner().invoke(
        cli, ["job", "logs", "sheets-load-cashin", "--execution", "7792", "--stderr"]
    )
    assert result.exit_code == 0, result.output
    assert "KeyError: 'MRR'" in result.output
    assert "rows: 12" not in result.output and "=== stdout ===" not in result.output

    both = CliRunner().invoke(
        cli, ["job", "logs", "sheets-load-cashin", "--stdout", "--stderr", "--tail", "1"]
    )
    assert both.exit_code == 0, both.output
    assert "rows: 12" in both.output and "KeyError: 'MRR'" in both.output


def test_logs_of_an_execution_with_no_log_files_yet_say_so_and_fail(
    monkeypatch, tmp_path
):
    # A running Python job has no log files yet: the CLI said "downloaded to the working
    # directory" and exited 0 (live route level 2 sim, F8; minihops 2026-12-11).
    execution = SimpleNamespace(
        id=14363, state="RUNNING", download_logs=lambda path=None: (None, None)
    )
    job = SimpleNamespace(get_executions=lambda: [execution])
    monkeypatch.setattr(
        session,
        "get_project",
        lambda ctx: SimpleNamespace(
            get_job_api=lambda: SimpleNamespace(get_job=lambda name: job)
        ),
    )
    monkeypatch.chdir(tmp_path)
    done = CliRunner().invoke(cli, ["job", "logs", "probe"])
    assert done.exit_code == 1, done.output
    assert "No logs yet for execution #14363 of 'probe' (RUNNING): it has not ended yet." in done.output
    assert "downloaded" not in done.output and "(empty)" not in done.output


def test_logs_of_an_ended_execution_with_no_log_files_say_it_wrote_none(
    monkeypatch, tmp_path
):
    execution = SimpleNamespace(
        id=9, state="FAILED", download_logs=lambda path=None: (None, None)
    )
    job = SimpleNamespace(get_executions=lambda: [execution])
    monkeypatch.setattr(
        session,
        "get_project",
        lambda ctx: SimpleNamespace(
            get_job_api=lambda: SimpleNamespace(get_job=lambda name: job)
        ),
    )
    monkeypatch.chdir(tmp_path)
    done = CliRunner().invoke(cli, ["job", "logs", "probe"])
    assert done.exit_code == 1, done.output
    assert "Execution #9 of 'probe' (FAILED) wrote no logs." in done.output
    assert "not ended" not in done.output
