"""Exercise the source-checkout adapters without starting a campaign."""

import hashlib
import json
import os
import runpy
import sys
import tempfile
import unittest
from contextlib import redirect_stdout
from io import StringIO
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

DRIVERS = Path(__file__).resolve().parents[1]


class DriverTest(unittest.TestCase):
    def test_sync_probe_receives_settings_without_replacing_server(self):
        check = Mock(return_value={"case": "queue"})
        probe = SimpleNamespace(check_queue=check)
        driver = DRIVERS / "measure_sync_queue_local.py"
        with tempfile.TemporaryDirectory() as work:
            binary = Path(work) / "server"
            binary.write_bytes(b"fixture")
            output = StringIO()
            with (
                patch.dict(sys.modules, check_async_queue_local=probe),
                redirect_stdout(output),
                patch.object(sys, "argv", [str(driver), str(binary)]),
            ):
                runpy.run_path(str(driver), run_name="__main__")
            report = json.loads(output.getvalue())
            self.assertEqual(
                report["binarySha256"], hashlib.sha256(b"fixture").hexdigest()
            )
            self.assertEqual(report["case"], "queue")
            check.assert_called_once()
            self.assertEqual(check.call_args.args[0], binary.resolve())
            self.assertEqual(
                list(check.call_args.kwargs["extra_args"]), report["startupArguments"]
            )
            self.assertIn(
                "--nanofaas.admission.profile=SYNC_QUEUE", report["startupArguments"]
            )

    def test_catalog_alternates_baseline_and_candidate(self):
        with (
            patch.dict(sys.modules, sdk_process_check=Mock()),
            patch.object(sys, "path", [str(DRIVERS), *sys.path]),
        ):
            driver = runpy.run_path(str(DRIVERS / "measure_catalog_mutations.py"))
        main = driver["main"]
        output = StringIO()
        with (
            patch.dict(main.__globals__, measure=Mock(return_value={})),
            redirect_stdout(output),
            patch.object(sys, "argv", ["measure", "base", "candidate"]),
        ):
            main()
        header, *rows = [json.loads(line) for line in output.getvalue().splitlines()]
        self.assertEqual(header["mutations"], 24)
        self.assertEqual(
            [row["build"] for row in rows],
            ["baseline", "candidate", "candidate", "baseline", "baseline", "candidate"],
        )

    def test_profile_drivers_select_metrics_and_composition(self):
        for name in (
            "measure_timer_profiles_local",
            "measure_concurrency_profiles_local",
        ):
            server = Mock(side_effect=RuntimeError("stop before server"))
            queue = SimpleNamespace(server=server, request=Mock(), rss=Mock())
            counters = SimpleNamespace(args_for=Mock(return_value=("--sync",)))
            args = [
                name,
                "--binary",
                __file__,
                "--composition",
                "sync",
                "--profiles",
                "basic",
            ]
            with (
                self.subTest(driver=name),
                patch.object(sys, "argv", args),
                patch.dict(
                    sys.modules,
                    check_async_queue_local=queue,
                    check_application_counters_local=counters,
                ),
                self.assertRaisesRegex(RuntimeError, "stop before server"),
            ):
                runpy.run_path(str(DRIVERS / (name + ".py")), run_name="__main__")
            counters.args_for.assert_called_once_with("sync")
            self.assertEqual(
                server.call_args.kwargs["extra_args"][:3],
                ("--sync", "--metrics-profile", "basic"),
            )

    def test_keyed_load_uses_the_rust_fixture_and_supplied_sdk(self):
        from contextlib import nullcontext

        queue = Mock()
        queue.server.return_value = nullcontext((8000, 8001, 42))
        sdk = Mock()
        sdk.callback_observer.return_value = nullcontext((8002, [], None))
        sdk.child.side_effect = RuntimeError("stop before SDK")
        with (
            tempfile.TemporaryDirectory() as work,
            patch.dict(
                sys.modules, check_async_queue_local=queue, sdk_process_check=sdk
            ),
            patch.object(sys, "path", [str(DRIVERS), *sys.path]),
        ):
            root = Path(work).resolve()
            sdk.__file__ = str(root / "rust/scripts/sdk_process_check.py")
            run = runpy.run_path(str(DRIVERS / "check_sdk_python_keyed_load_local.py"))[
                "run"
            ]
            with (
                patch.dict(
                    run.__globals__,
                    verify_artifact=Mock(
                        return_value={"profile": "release", "effectiveModules": []}
                    ),
                ),
                self.assertRaisesRegex(RuntimeError, "stop before SDK"),
            ):
                run(root, Path("python"), root / "sdk", legacy_callbacks=False)
            env = sdk.child.call_args.args[1]
            self.assertEqual(
                env["PYTHONPATH"].split(os.pathsep),
                [str(root / "rust/tests/fixtures"), str(root / "sdk/src")],
            )
