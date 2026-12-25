from nanolab.calibration.runner import summarize


def test_failed_and_missing_requests_do_not_become_low_latency_success():
    rows = [
        {"status": 503, "response_ms": 1, "lag_ms": 0},
        {"status": 200, "response_ms": 10, "lag_ms": 0, "service_ms": 5, "io_ms": 0},
    ]
    result = summarize(rows, 2, 2, 100)
    assert result["success"] == 1
    assert result["response_mean_ms"] == 10
    assert "unsuccessful requests" in result["invalid_reasons"]
    assert "too few completions for tails" in result["invalid_reasons"]


def test_missing_service_proof_and_generator_lag_invalidate_run():
    rows = [{"status": 200, "response_ms": 10, "lag_ms": 100}] * 60
    result = summarize(rows, 60, 10, 100)
    assert result["success"] == 0
    assert result["invalid_reasons"]


def test_non_json_http_refusal_keeps_status_code():
    import asyncio
    import time

    import httpx

    from nanolab.calibration.measurement import invoke

    async def exercise():
        async with httpx.AsyncClient(
            transport=httpx.MockTransport(
                lambda request: httpx.Response(429, text="busy")
            )
        ) as client:
            return await invoke(client, "http://example/invoke", {}, time.monotonic())

    result = asyncio.run(exercise())
    assert result["status"] == 429
    assert "service_ms" not in result


def test_successful_rust_checksum_is_not_an_error():
    import asyncio
    import time

    import httpx

    from nanolab.calibration.measurement import invoke

    async def exercise():
        async with httpx.AsyncClient(
            transport=httpx.MockTransport(
                lambda request: httpx.Response(
                    200, json={"executionId": "abc", "output": 123}
                )
            )
        ) as client:
            return await invoke(client, "http://example/invoke", {}, time.monotonic())

    result = asyncio.run(exercise())
    assert result["output"] == 123
    assert "error" not in result


def test_queue_timer_delta_requires_the_same_cohort():
    import pytest

    from nanolab.calibration.runner import queue_mean

    before = (
        'function_queue_wait_ms_seconds_count{function="calibration"} 10\n'
        'function_queue_wait_ms_seconds_sum{function="calibration"} 1\n'
    )
    after = (
        'function_queue_wait_ms_seconds_count{function="calibration"} 12\n'
        'function_queue_wait_ms_seconds_sum{function="calibration"} 1.1\n'
    )
    assert queue_mean(before, after, 2) == pytest.approx(50)
    with pytest.raises(ValueError, match="physical completions"):
        queue_mean(before, after, 3)


def test_cleanup_finds_startup_orphans_and_continues_after_one_failure(
    tmp_path, monkeypatch
):
    import pytest

    import nanolab.calibration.runner as runner

    removed = []

    def docker(*args, **kwargs):
        if args[:3] == ("docker", "ps", "-aq"):
            if args[-1] == "label=nanolab.calibration=owned-run":
                return "startup-orphan\nregistered"
            assert args[-1] == "label=io.nanofaas.function=owned-run/calibration"
            return "managed"
        if args[:3] == ("docker", "rm", "-f"):
            removed.append(args[-1])
            if args[-1] == "registered":
                raise RuntimeError("temporary removal error")
        return ""

    monkeypatch.setattr(runner, "command", docker)
    with pytest.raises(RuntimeError, match="cleanup incomplete"):
        runner.cleanup("owned-run", ["registered"], None, None, tmp_path)
    assert set(removed) == {"startup-orphan", "registered", "managed"}
    assert (tmp_path / "cleanup-failures.json").exists()


def test_the_server_is_configured_without_options_of_one_implementation():
    """JVM options left a Rust server without its network and namespace."""
    import nanolab.calibration.runner as runner

    arguments = runner.server_environment("run-1", [0, 1], ["/bin/nanofaas"])
    settings = dict(value.split("=", 1) for value in arguments[1::2])

    assert set(arguments[::2]) == {"-e"}
    # The Rust server refuses to start when it receives JVM options.
    assert "JAVA_TOOL_OPTIONS" not in settings
    assert settings["NANOFAAS_CONTAINERLOCAL_NETWORKNAME"] == "run-1"
    assert settings["NANOFAAS_CONTAINERLOCAL_NAMESPACE"] == "run-1"
    assert settings["NANOFAAS_CONTAINERLOCAL_CPUSET"] == "0,1"
    assert settings["NANOFAAS_ADMISSION_PROFILE"] == "sync-queue"
    assert settings["SYNCQUEUE_ADMISSIONENABLED"] == "false"
    assert not any("-D" in value for value in settings.values())


def test_only_a_jvm_server_receives_the_heap_limits():
    import nanolab.calibration.runner as runner

    arguments = runner.server_environment("run-1", [0], ["/opt/jre/bin/java", "@args"])

    assert "JAVA_TOOL_OPTIONS=-Xms128m -Xmx512m" in arguments
