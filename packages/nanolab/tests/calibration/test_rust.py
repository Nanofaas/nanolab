import pytest

from nanolab.calibration.rust import (
    RustCalibrationConfig,
    physical_service,
    select_cpus,
)


def test_rust_defaults_use_all_five_original_inputs():
    config = RustCalibrationConfig()
    assert len(config.workloads) == 5
    assert config.payloads()["one-shot-memory"]["working_set_bytes"] == 25165824
    with pytest.raises(ValueError, match="workload"):
        RustCalibrationConfig(workloads=["io"])
    with pytest.raises(ValueError, match="envelope"):
        RustCalibrationConfig(test_loads=[1.5])


def test_proof_requires_matching_terminal_success_and_finite_duration():
    proof = {
        "executionId": "abc",
        "incarnation": "process-1",
        "state": "RELEASED",
        "handlerStarted": True,
        "responseStatus": "success",
        "occupancySeconds": 0.125,
    }
    assert physical_service(proof, "abc") == 125
    for patch in (
        {"state": "ACTIVE"},
        {"occupancySeconds": float("nan")},
        {"executionId": "other"},
        {"handlerStarted": False},
    ):
        with pytest.raises(ValueError, match="physical release"):
            physical_service(proof | patch, "abc")


def test_smt_siblings_never_straddle_function_and_platform():
    topology = {"cpus": [{"cpu": i, "core": i % 4, "socket": 0} for i in range(8)]}
    function, platform, observer = select_cpus(topology)
    assert function == [0, 1, 4, 5]
    assert platform == [2, 6]
    assert observer == [3, 7]
    with pytest.raises(ValueError, match="physical core groups"):
        select_cpus({"cpus": topology["cpus"][:2]})


def test_remote_driver_imports_without_operator_cloud_dependencies():
    import subprocess
    import sys
    from pathlib import Path

    source = Path(__file__).resolve().parents[2] / "src"
    code = """
import importlib.abc, sys
class BlockCloud(importlib.abc.MetaPathFinder):
    def find_spec(self, fullname, path, target=None):
        if fullname.split('.')[0] in {'sonata_engine', 'sonata_tasks'}:
            raise ModuleNotFoundError(fullname)
sys.meta_path.insert(0, BlockCloud())
sys.path.insert(0, sys.argv[1])
import nanolab.calibration.rust_runner
import nanolab.calibration.loadgen
"""
    result = subprocess.run(
        [sys.executable, "-c", code, str(source)], capture_output=True, text=True
    )
    assert result.returncode == 0, result.stderr


def test_idle_window_includes_the_same_runtime_polling_overhead():
    import asyncio

    from nanolab.calibration.rust_runner import sample_window

    class Function:
        count = 0

        def sample(self):
            return {"time": self.count}

        async def active(self, client):
            self.count += 1
            return 0

    fn = Function()
    rows = asyncio.run(sample_window(fn, None, 0.01, interval=0.001))
    assert len(rows) >= 2
    assert fn.count == len(rows)
    assert all(row["active"] == 0 for row in rows)


def test_control_channel_keepalive_precedes_azure_idle_expiry():
    import socket

    from nanolab.calibration.loadgen import configure_keepalive

    idle_option = getattr(socket, "TCP_KEEPIDLE", None)
    if idle_option is None:
        idle_option = socket.TCP_KEEPALIVE
    with socket.socket() as connection:
        configure_keepalive(connection)
        assert connection.getsockopt(socket.SOL_SOCKET, socket.SO_KEEPALIVE) != 0
        assert connection.getsockopt(socket.IPPROTO_TCP, idle_option) == 60
        assert connection.getsockopt(socket.IPPROTO_TCP, socket.TCP_KEEPINTVL) == 20
        assert connection.getsockopt(socket.IPPROTO_TCP, socket.TCP_KEEPCNT) == 3


def test_fixed_rates_select_only_requested_cells_and_fit_loadgen_limits():
    rates = {"one-shot-memory/c4/s0.5": [0.95, 1.05, 1.15]}
    config = RustCalibrationConfig(fixed_rps=rates, minimum_arrivals=200)
    assert config.fixed_rps == rates
    with pytest.raises(ValueError, match="fixed rate"):
        RustCalibrationConfig(fixed_rps={"one-shot-memory/c4/s0.5": [0.01]})
    with pytest.raises(ValueError, match="fixed rate"):
        RustCalibrationConfig(fixed_rps={"one-shot-memory/c3/s0.5": [1.0]})
