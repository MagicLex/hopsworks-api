"""Waits read the reasons in the KubeMonitorDTO bodies the backend sends; only HTTP is fake."""

from __future__ import annotations

from unittest import mock

from hopsworks.cli import notebook_api, waits

from tests.cli.conftest import PENDING_REASON, backend


PENDING = "Server is in pending state - waiting to be scheduled"


def test_an_app_names_why_its_pod_is_not_scheduled():
    assert waits.kube_reason(backend("app_pending")["kubeMonitor"]) == PENDING_REASON
    assert waits.kube_reason(backend("app_running")["kubeMonitor"]) is None


def test_an_app_names_its_failing_readiness_probe():
    app = backend("app_running")
    probe = {
        "type": "Warning",
        "reason": "Unhealthy",
        "age": "5s",
        "from": "kubelet",
        "message": "Readiness probe failed: HTTP probe failed with statuscode: 503",
    }
    pod = {
        "name": "pythonapp-blah--hopsable-test-echo-67cb65cbd9-q4m8z",
        "status": "Running",
        "ready": False,
        "events": {"items": [probe]},
    }
    app["kubeMonitor"]["deployment"]["pods"] = {"items": [pod], "count": 1}
    assert waits.kube_reason(app["kubeMonitor"]) == (
        "Unhealthy: Readiness probe failed: HTTP probe failed with statuscode: 503"
    )


def test_the_jupyter_wait_names_the_pending_reason_and_hides_the_token(clock):
    running = {
        "hostName": "jupyter-blah--hopsabl2.blah.svc.cluster.local",
        "port": 8888,
        "token": "t",
        "ready": True,
        "status": "Server is running",
    }
    starting = {"status": "Server is starting", "ready": False}
    answers = {
        "running": iter([{"status": PENDING, "ready": False}, starting, running]),
        # Pending, then up with the Unhealthy event of its first readiness probe.
        "monitor": iter([backend("jupyter_pending"), backend("jupyter_monitor")]),
    }

    def send(method, path, **kwargs):
        return next(answers[path[-1]])

    fake = mock.Mock(_base_url="https://h", _verify=True)
    fake._send_request.side_effect = send
    with (
        mock.patch.object(notebook_api.client, "_get_instance", return_value=fake),
        mock.patch.object(notebook_api.Jupyter, "wait_ready"),
        mock.patch.object(waits.click, "echo") as echo,
    ):
        notebook_api.connect(2167, timeout=300)
    lines = [call.args[0] for call in echo.call_args_list]
    assert lines[0] == f"Jupyter: {PENDING}: {PENDING_REASON} (0 s)"
    # The readiness probe's reason shows, without the token its URL carries.
    assert lines[1].startswith(
        "Jupyter: Server is starting: Unhealthy: Readiness probe failed: Get "
    )
    assert "token=<hidden>" in lines[1]
    assert "connect: connection refused (2 s)" in lines[1]
    assert not any("token=" in line and "<hidden>" not in line for line in lines)


def _slept(watch, clock, times):
    slept = []

    def sleep(seconds):
        slept.append(round(seconds, 3))
        clock[0] += seconds

    with (
        mock.patch.object(waits.time, "monotonic", side_effect=lambda: clock[0]),
        mock.patch.object(waits.time, "sleep", side_effect=sleep),
    ):
        for _ in range(times):
            watch.sleep()
    return slept


def test_a_watch_with_a_shortest_sleep_sleeps_a_tenth_of_the_time_waited():
    """What ends in seconds is seen within half a second; a long wait is read every interval."""
    clock = [100.0]
    with mock.patch.object(waits.time, "monotonic", side_effect=lambda: clock[0]):
        watch = waits.Watch("job: execution #1", 600, 3.0, 0.5)
    slept = _slept(watch, clock, 40)
    assert slept[:11] == [0.5] * 11  # until 5 s have passed
    assert slept[11] == 0.55
    assert slept == sorted(slept)
    assert slept[-1] == 3.0
    assert max(slept) == 3.0


def test_a_watch_without_a_shortest_sleep_keeps_its_interval():
    clock = [0.0]
    with mock.patch.object(waits.time, "monotonic", side_effect=lambda: clock[0]):
        watch = waits.Watch("App echo", 600, 3.0)
    assert _slept(watch, clock, 5) == [3.0] * 5


def test_a_job_wait_has_a_shortest_sleep():
    from hopsworks.cli.commands import job as job_cmd

    seen = {}

    def follow(job, name, ident, watch, timeout):
        seen["watch"] = watch
        return mock.MagicMock(success=True)

    with mock.patch.object(job_cmd, "_follow", side_effect=follow):
        job_cmd._await(mock.MagicMock(), "j", mock.MagicMock(id=1), None)
    assert (seen["watch"].shortest_s, seen["watch"].interval_s) == (0.5, 3.0)
