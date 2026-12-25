"""Run the rootless cleanup script against isolated command and home fixtures."""

import json
import os
import shutil
import socket
import struct
import subprocess
import threading
from pathlib import Path

import pytest
import yaml
from sonata_engine import TaskInputs
from sonata_tasks.tasks.models import CommandTaskSpec, TaskResult

from nanolab.tasks.containerd_rootless import RootlessRun
from nanolab.tasks.resources import ContainerdResourceCheckTask
from nanolab.workspace.paths import bundled_assets_root

SESSION = bundled_assets_root() / "containerd-rootless/session.sh"


@pytest.fixture
def session_home(tmp_path: Path) -> tuple[Path, dict[str, str]]:
    home = tmp_path / "home"
    binaries = tmp_path / "bin"
    home.mkdir()
    binaries.mkdir()
    scripts = {
        "getent": (
            '#!/bin/sh\nprintf "tester:x:1000:1000::%s:/bin/bash\\n" "$TEST_HOME"\n'
        ),
        "rootlessctl": (
            '#!/bin/sh\nfor last do :; done\ncase " $* " in\n'
            '  *" add-ports "*)\n'
            '    case "$last" in\n'
            "      *:8080:*) echo 42 ;;\n"
            "      *:8081:*) echo 43 ;;\n"
            "      *) echo 41 ;;\n"
            "    esac ;;\n"
            '  *" list-ports "*) cat "$TEST_PORTS" ;;\n'
            '  *" remove-ports "*) printf "port %s\\n" "$last" >> "$TEST_LOG" ;;\n'
            "  *) exit 2 ;;\nesac\n"
        ),
        "nerdctl": (
            '#!/bin/sh\nfor last do :; done\ncase " $* " in\n'
            '  *" ps "*) printf "owned-container\\n" ;;\n'
            '  *" rm "*) printf "container %s\\n" "$last" >> "$TEST_LOG" ;;\n'
            "  *) exit 2 ;;\nesac\n"
        ),
        "systemctl": '#!/bin/sh\nprintf "systemctl %s\\n" "$*" >> "$TEST_LOG"\n',
        "curl": "#!/bin/sh\nexit 0\n",
        "ctr": (
            '#!/bin/sh\nfor last do :; done\ncase " $* " in\n'
            '  *" containers list --quiet "*) cat "$TEST_CTR_DIR/ids" ;;\n'
            '  *" containers info "*)\n'
            '    printf "inspect %s\\n" "$last" >> "$TEST_LOG"\n'
            '    cat "$TEST_CTR_DIR/$last.json" ;;\n'
            "  *) exit 2 ;;\nesac\n"
        ),
    }
    for name, script in scripts.items():
        target = binaries / name
        target.write_text(script)
        target.chmod(0o755)
    ports = tmp_path / "ports"
    ports.write_text(
        "ID PROTO PARENTIP PARENTPORT CHILDPORT\n"
        "41 tcp 127.0.0.1 5000 5000\n"
        "42 tcp 0.0.0.0 8080 8080\n"
        "43 tcp 0.0.0.0 8081 8081\n"
        "44 tcp 0.0.0.0 9090 9090\n"
        "99 tcp 0.0.0.0 9999 9999\n"
    )
    env = {
        **os.environ,
        "PATH": f"{binaries}:{os.environ['PATH']}",
        "TEST_HOME": str(home),
        "TEST_PORTS": str(ports),
        "TEST_LOG": str(tmp_path / "commands.log"),
        "TEST_CTR_DIR": str(tmp_path / "ctr"),
    }
    env.pop("NANOFAAS_PLATFORM_ROOT", None)
    return home, env


def _run(
    action: str, home: Path, env: dict[str, str], *args: str
) -> subprocess.CompletedProcess[str]:
    result = subprocess.run(
        ["bash", str(SESSION), action, "run123", str(home), *args],
        env=env,
        capture_output=True,
        text=True,
        check=False,
    )
    assert result.returncode == 0, result.stderr
    return result


def _container(
    directory: Path,
    identifier: str,
    *,
    function: str,
    replica: str = "1",
    backend: str = "containerd",
    managed: str = "true",
) -> None:
    (directory / f"{identifier}.json").write_text(
        json.dumps(
            {
                "ID": identifier,
                "Labels": {
                    "io.nanofaas.backend": backend,
                    "io.nanofaas.managed": managed,
                    "io.nanofaas.function": function,
                    "io.nanofaas.replica": replica,
                },
                "Spec": {"linux": {"resources": {}}},
            }
        )
    )


def test_normal_release_removes_only_owned_ports_and_unit(
    session_home: tuple[Path, dict[str, str]],
) -> None:
    home, env = session_home
    state = home / ".local/share/nanolab/containerd-rootless/run123"
    state.mkdir(parents=True)
    unit = home / ".config/systemd/user/nanofaas-run123.service"
    unit.parent.mkdir(parents=True)
    unit.write_text("owned")
    for name, port in {
        "registry": 41,
        "api": 42,
        "management": 43,
        "prometheus": 44,
    }.items():
        (state / f"port-{name}").write_text(f"{port}\n")
    for name in (
        "registry-owned",
        "prometheus-owned",
        "control-plane.env",
        "prometheus.yml",
    ):
        (state / name).touch()

    for action in ("prometheus-stop", "control-stop", "registry-stop"):
        _run(action, home, env)

    assert not unit.exists()
    assert not any(state.iterdir())
    log = Path(env["TEST_LOG"]).read_text()
    assert [line for line in log.splitlines() if line.startswith("port ")] == [
        "port 44",
        "port 43",
        "port 42",
        "port 41",
    ]
    assert "port 99" not in log


def test_partial_control_acquisition_releases_existing_api_port(
    session_home: tuple[Path, dict[str, str]],
) -> None:
    home, env = session_home
    state = home / ".local/share/nanolab/containerd-rootless/run123"
    state.mkdir(parents=True)
    (state / "port-api").write_text("42\n")
    (state / "control-plane.env").touch()
    unit = home / ".config/systemd/user/nanofaas-run123.service"
    unit.parent.mkdir(parents=True)
    unit.write_text("partially started")

    _run("control-stop", home, env)

    assert not unit.exists()
    assert not (state / "control-plane.env").exists()
    assert not (state / "port-api").exists()
    assert [
        line
        for line in Path(env["TEST_LOG"]).read_text().splitlines()
        if line.startswith("port ")
    ] == ["port 42"]


def test_inspect_owned_resolves_hashed_id_and_ignores_foreign_container(
    session_home: tuple[Path, dict[str, str]],
) -> None:
    home, env = session_home
    directory = Path(env["TEST_CTR_DIR"])
    directory.mkdir()
    owned = "nanofaas-word-stats-java-0123456789-r1"
    foreign = ("wrong-backend", "unmanaged", "wrong-function", "wrong-replica")
    (directory / "ids").write_text("".join(f"{name}\n" for name in (*foreign, owned)))
    _container(
        directory, foreign[0], function="word-stats-java", backend="container-local"
    )
    _container(directory, foreign[1], function="word-stats-java", managed="false")
    _container(directory, foreign[2], function="another-function")
    _container(directory, foreign[3], function="word-stats-java", replica="2")
    _container(directory, owned, function="word-stats-java")

    result = _run("inspect-owned", home, env, "word-stats-java", "1")

    assert json.loads(result.stdout)["ID"] == owned
    assert f"inspect {owned}" in Path(env["TEST_LOG"]).read_text()


def test_resource_task_inspects_the_id_resolved_from_owned_labels(
    session_home: tuple[Path, dict[str, str]],
) -> None:
    home, env = session_home
    directory = Path(env["TEST_CTR_DIR"])
    directory.mkdir()
    owned = "nanofaas-word-stats-java-0123456789-r1"
    (directory / "ids").write_text(f"{owned}\n")
    _container(directory, owned, function="word-stats-java")

    class ShellExecutor:
        def binding_key(self, role: str) -> str:
            return f"session:{role}"

        def run(self, task: CommandTaskSpec, *, dry_run: bool = False) -> TaskResult:
            result = subprocess.run(
                task.argv, env=env, capture_output=True, text=True, check=False
            )
            return TaskResult(
                task_id=task.task_id,
                status="passed" if result.returncode == 0 else "failed",
                return_code=result.returncode,
                stdout=result.stdout,
                stderr=result.stderr,
            )

    task = ContainerdResourceCheckTask(
        function="word-stats-java",
        replica=1,
        resources=None,
        run=RootlessRun("run123", home, SESSION),
        executor=ShellExecutor(),
        role="stack",
    )

    task.run(TaskInputs.empty())

    assert Path(env["TEST_LOG"]).read_text().splitlines() == [f"inspect {owned}"]


def test_control_restart_keeps_run_owned_registry_and_provider_state(
    session_home: tuple[Path, dict[str, str]], tmp_path: Path
) -> None:
    home, env = session_home
    runner = tmp_path / "runner"
    runner.mkdir()
    script = runner / "session.sh"
    script.write_bytes(SESSION.read_bytes())
    (runner / "provision.sh").write_text("#!/bin/sh\nexit 0\n")
    repo = tmp_path / "repo"
    template = repo / "deploy/containerd-rootless/nanofaas.service"
    template.parent.mkdir(parents=True)
    template.write_text(
        "[Service]\nEnvironmentFile=@NANOLAB_ENV_FILE@\n"
        "ExecStart=@NANOFAAS_ROOT@/start-control-plane.sh\n"
    )

    for action in ("control-start", "control-restart"):
        result = subprocess.run(
            ["bash", str(script), action, "run123", str(repo)],
            env=env,
            capture_output=True,
            text=True,
            check=False,
        )
        assert result.returncode == 0, result.stderr

    state = home / ".local/share/nanolab/containerd-rootless/run123"
    values = dict(
        line.split("=", 1)
        for line in (state / "control-plane.env").read_text().splitlines()
    )
    assert values["NANOFAAS_REGISTRY_PATH"] == str(state / "functions.json")
    assert values["NANOFAAS_CONTAINERD_STATEDIRECTORY"] == str(state / "containerd")
    assert values["NANOFAAS_CONTAINERD_CNICACHEDIRECTORY"] == str(state / "cni-cache")
    assert (state / "containerd").is_dir()
    assert (state / "cni-cache").is_dir()


def test_control_restart_retries_connection_reset_until_ready(
    session_home: tuple[Path, dict[str, str]],
) -> None:
    home, env = session_home
    unit = home / ".config/systemd/user/nanofaas-run123.service"
    unit.parent.mkdir(parents=True)
    unit.write_text("owned")
    listener = socket.socket()
    listener.bind(("127.0.0.1", 0))
    listener.listen()
    listener.settimeout(3)
    attempts = []

    def serve() -> None:
        try:
            for attempt in range(2):
                connection, _ = listener.accept()
                with connection:
                    connection.recv(4096)
                    attempts.append(attempt)
                    if attempt == 0:
                        connection.setsockopt(
                            socket.SOL_SOCKET,
                            socket.SO_LINGER,
                            struct.pack("ii", 1, 0),
                        )
                    else:
                        connection.sendall(
                            b"HTTP/1.1 200 OK\r\nContent-Length: 2\r\n\r\nok"
                        )
        except TimeoutError:
            pass

    thread = threading.Thread(target=serve, daemon=True)
    thread.start()
    binary = Path(env["PATH"].split(":", 1)[0]) / "curl"
    binary.write_text(
        '#!/bin/bash\nargs=("$@")\nargs[${#args[@]}-1]=$TEST_CURL_URL\n'
        'exec "$TEST_REAL_CURL" "${args[@]}"\n'
    )
    binary.chmod(0o755)
    env["TEST_REAL_CURL"] = shutil.which("curl") or "curl"
    env["TEST_CURL_URL"] = f"http://127.0.0.1:{listener.getsockname()[1]}/ready"
    try:
        result = subprocess.run(
            ["bash", str(SESSION), "control-restart", "run123", str(home)],
            env=env,
            capture_output=True,
            text=True,
            check=False,
        )
    finally:
        thread.join(timeout=4)
        listener.close()

    assert result.returncode == 0, result.stderr
    assert attempts == [0, 1]


def test_soak_control_start_sets_actual_artifact_limits_and_cleans_owned_dropin(
    session_home: tuple[Path, dict[str, str]], tmp_path: Path
) -> None:
    home, env = session_home
    runner = tmp_path / "runner"
    runner.mkdir()
    script = runner / "session.sh"
    script.write_bytes(SESSION.read_bytes())
    (runner / "provision.sh").write_text("#!/bin/sh\nexit 0\n")
    repo = tmp_path / "repo"
    template = repo / "deploy/containerd-rootless/nanofaas.service"
    template.parent.mkdir(parents=True)
    template.write_text(
        "[Service]\nEnvironmentFile=@NANOLAB_ENV_FILE@\nExecStart=@NANOFAAS_ROOT@/start-control-plane.sh\n"
    )
    artifact = repo / "platform/control-plane/build/libs/app.jar"
    artifact.parent.mkdir(parents=True)
    artifact.write_bytes(b"actual jar")
    result = subprocess.run(
        [
            "bash",
            str(script),
            "control-start",
            "run123",
            str(repo),
            "0",
            "",
            "jvm",
            str(artifact),
            "2",
            "1073741824",
        ],
        env=env,
        capture_output=True,
        text=True,
        check=False,
    )
    assert result.returncode == 0, result.stderr
    state = home / ".local/share/nanolab/containerd-rootless/run123"
    values = dict(
        line.split("=", 1)
        for line in (state / "control-plane.env").read_text().splitlines()
    )
    assert values["NANOFAAS_CONTROL_PLANE_MODE"] == "jvm"
    assert values["NANOFAAS_CONTROL_PLANE_ARTIFACT"] == str(artifact)
    dropin = home / ".config/systemd/user/nanofaas-run123.service.d/limits.conf"
    assert "CPUQuota=200%" in dropin.read_text()
    assert "MemoryMax=1073741824" in dropin.read_text()
    _run("control-stop", home, env)
    assert not dropin.exists()
    assert not (state / "soak-limits-owned").exists()


@pytest.mark.parametrize("matches", [0, 2])
def test_inspect_owned_rejects_missing_or_ambiguous_matches(
    session_home: tuple[Path, dict[str, str]], matches: int
) -> None:
    home, env = session_home
    directory = Path(env["TEST_CTR_DIR"])
    directory.mkdir()
    identifiers = [
        f"nanofaas-word-stats-java-{index:010d}-r1" for index in range(matches)
    ]
    (directory / "ids").write_text(
        "".join(f"{identifier}\n" for identifier in identifiers)
    )
    for identifier in identifiers:
        _container(directory, identifier, function="word-stats-java")

    result = subprocess.run(
        [
            "bash",
            str(SESSION),
            "inspect-owned",
            "run123",
            str(home),
            "word-stats-java",
            "1",
        ],
        env=env,
        capture_output=True,
        text=True,
        check=False,
    )

    assert result.returncode != 0
    assert "expected exactly one" in result.stderr


def _rust_container(directory: Path, identifier: str, function: str) -> None:
    """Write what Rust records: an owner label, and the name in the process."""
    (directory / f"{identifier}.json").write_text(
        json.dumps(
            {
                "ID": identifier,
                "Labels": {"io.nanofaas.container-owner": "0123456789abcdef"},
                "Spec": {"process": {"env": [f"FUNCTION_NAME={function}"]}},
            }
        )
    )


def test_a_replica_of_the_rust_server_is_found_by_its_function_name(
    session_home: tuple[Path, dict[str, str]],
) -> None:
    home, env = session_home
    directory = Path(env["TEST_CTR_DIR"])
    directory.mkdir()
    containers = {"nanofaas-aa": "word-stats", "nanofaas-bb": "word-stats-java"}
    (directory / "ids").write_text("".join(f"{name}\n" for name in containers))
    for identifier, function in containers.items():
        _rust_container(directory, identifier, function)

    result = _run("inspect-owned", home, env, "word-stats", "1")
    assert json.loads(result.stdout)["ID"] == "nanofaas-aa"

    binary = Path(env["PATH"].split(":", 1)[0]) / "nerdctl"
    binary.write_text(
        '#!/bin/sh\ncase "$*" in *container-owner*) cat "$TEST_CTR_DIR/ids" ;; esac\n'
    )
    result = _run("managed-ids", home, env, "word-stats")
    assert result.stdout.split() == ["nanofaas-aa"]


def test_session_leaves_the_snapshotter_to_containerd(
    session_home: tuple[Path, dict[str, str]],
) -> None:
    # containerd's default, overlayfs. The native snapshotter copied every root
    # filesystem and containerd prepares snapshots one at a time, so replicas
    # started together were created one after another.
    home, env = session_home
    binary = Path(env["PATH"].split(":", 1)[0]) / "nerdctl"
    binary.write_text('#!/bin/sh\nprintf "%s\\n" "${CONTAINERD_SNAPSHOTTER:-unset}"\n')
    binary.chmod(0o755)

    result = _run("managed-ids", home, env, "word-stats-java")

    assert result.stdout.strip() == "unset"


def test_control_log_reads_the_run_units_journal(
    session_home: tuple[Path, dict[str, str]],
) -> None:
    # The rootless control plane is a systemd user unit; its log is the journal.
    home, env = session_home
    binary = Path(env["PATH"].split(":", 1)[0]) / "journalctl"
    binary.write_text('#!/bin/sh\nprintf "%s\\n" "$*"\n')
    binary.chmod(0o755)

    result = _run("control-log", home, env)

    assert result.stdout.strip() == (
        "--user --unit nanofaas-run123.service --no-pager --output short-iso"
    )


@pytest.mark.parametrize(
    ("name", "value"),
    [
        ("NANOFAAS_METRICS_PROFILE", "advanced"),
        ("NANOFAAS_METRICS_PROFILE", None),
        ("NANOFAAS_ADMIN_RUNTIMECONFIG_ENABLED", "true"),
        ("NANOFAAS_ADMIN_RUNTIMECONFIG_ENABLED", None),
    ],
)
def test_control_start_passes_a_requested_setting_only(
    session_home: tuple[Path, dict[str, str]],
    tmp_path: Path,
    name: str,
    value: str | None,
) -> None:
    # A load test needs the advanced profile, as Helm sets it on k8s; a soak keeps
    # the one its recipe chose, which an environment variable would override.
    home, env = session_home
    runner = tmp_path / "runner"
    runner.mkdir()
    script = runner / "session.sh"
    script.write_bytes(SESSION.read_bytes())
    (runner / "provision.sh").write_text("#!/bin/sh\nexit 0\n")
    repo = tmp_path / "repo"
    template = repo / "deploy/containerd-rootless/nanofaas.service"
    template.parent.mkdir(parents=True)
    template.write_text(
        "[Service]\nEnvironmentFile=@NANOLAB_ENV_FILE@\nExecStart=@NANOFAAS_ROOT@/start-control-plane.sh\n"
    )
    if value is not None:
        env = {**env, name: value}

    result = subprocess.run(
        ["bash", str(script), "control-start", "run123", str(repo), "0", ""],
        env=env,
        capture_output=True,
        text=True,
        check=False,
    )

    assert result.returncode == 0, result.stderr
    state = home / ".local/share/nanolab/containerd-rootless/run123"
    values = dict(
        line.split("=", 1)
        for line in (state / "control-plane.env").read_text().splitlines()
    )
    assert values.get(name) == value


def test_prometheus_labels_the_control_plane_as_the_catalogue_selects_it(
    session_home: tuple[Path, dict[str, str]], tmp_path: Path
) -> None:
    # The catalogue selects app="nanofaas-control-plane", which k8s gets from the
    # pod label and Compose from its static target: unlabelled, 23 required
    # series matched nothing.
    home, env = session_home
    runner = tmp_path / "runner"
    runner.mkdir()
    script = runner / "session.sh"
    script.write_bytes(SESSION.read_bytes())
    (runner / "provision.sh").write_text("#!/bin/sh\nexit 0\n")
    nerdctl = Path(env["PATH"].split(":", 1)[0]) / "nerdctl"
    nerdctl.write_text("#!/bin/sh\nexit 0\n")

    result = subprocess.run(
        ["bash", str(script), "prometheus-start", "run123", str(tmp_path / "repo")],
        env=env,
        capture_output=True,
        text=True,
        check=False,
    )

    assert result.returncode == 0, result.stderr
    config = yaml.safe_load(
        (
            home / ".local/share/nanolab/containerd-rootless/run123/prometheus.yml"
        ).read_text()
    )
    [target] = config["scrape_configs"][0]["static_configs"]
    assert target["labels"] == {"app": "nanofaas-control-plane"}


@pytest.mark.parametrize(
    "fault",
    [
        None,
        "changed",
        "linked",
        "untracked",
        "duplicate",
        "report",
        "wrong-mode",
        "limits",
    ],
)
def test_platform_unit_binds_verified_java_distribution_without_soak_limits(
    session_home, tmp_path, fault
):
    import hashlib
    import shlex

    home, env = session_home
    runner = tmp_path / "runner"
    shutil.copytree(SESSION.parent, runner)
    (runner / "provision.sh").write_text("#!/bin/sh\nexit 0\n")
    output = tmp_path / "distribution"
    cp = output / "control-plane"
    cp.mkdir(parents=True)
    files = []
    for name in ("app.jar", "launch.args", "jvm.options"):
        body = b'"-jar"\n"app.jar"\n' if name == "launch.args" else b"original"
        (cp / name).write_bytes(body)
        files.append(
            {
                "path": f"control-plane/{name}",
                "sha256": hashlib.sha256(body).hexdigest(),
            }
        )
    if fault == "duplicate":
        files.append(files[0])
    report = output / "distribution.json"
    report.write_text(
        json.dumps(
            {
                "schemaVersion": 2,
                "components": [
                    {
                        "kind": "control-plane",
                        "name": "control-plane",
                        "sdk": "java",
                        "mode": "native" if fault == "wrong-mode" else "jvm",
                        "artifact": "control-plane/",
                        "image": {"status": "published"},
                        "files": files,
                    }
                ],
            }
        )
    )
    digest = hashlib.sha256(report.read_bytes()).hexdigest()
    if fault == "report":
        report.write_text(report.read_text() + " ")
    if fault == "changed":
        (cp / "app.jar").write_text("modified")
    if fault == "linked":
        (cp / "app.jar").rename(tmp_path / "outside")
        (cp / "app.jar").symlink_to(tmp_path / "outside")
    if fault == "untracked":
        (cp / "application.yml").write_text("unexpected")
    result = subprocess.run(
        [
            "bash",
            str(runner / "session.sh"),
            "control-start-distribution",
            "run123",
            str(output),
            digest,
            *(["0", "10"] if fault == "limits" else []),
        ],
        env=env,
        capture_output=True,
        text=True,
    )
    unit = home / ".config/systemd/user/nanofaas-run123.service"
    if fault:
        assert result.returncode != 0
        assert not unit.exists()
        assert "invalid distribution" in result.stderr.lower()
        return
    assert result.returncode == 0, result.stderr
    assert not unit.with_suffix(".service.d").exists()
    command = shlex.split(
        next(
            line.removeprefix("ExecStart=")
            for line in unit.read_text().splitlines()
            if line.startswith("ExecStart=")
        )
    )
    runtime = tmp_path / "runtime/containerd-rootless"
    runtime.mkdir(parents=True)
    (runtime / "child_pid").write_text("123\n")
    env["XDG_RUNTIME_DIR"] = str(runtime.parent)
    env["HOME"] = str(home)
    enter = tmp_path / "bin/nsenter"
    # The JVM can start in a different directory after entering the mount namespace.
    enter.write_text('#!/bin/sh\ncd /\npwd\nprintf "%s\\n" "$@"\n')
    enter.chmod(0o755)
    started = subprocess.run(
        command, env=env, capture_output=True, text=True, check=True
    )
    cwd, *args = started.stdout.splitlines()
    [options] = [arg[1:] for arg in args if arg.startswith("@")]
    assert Path(cwd, options).samefile(cp / "jvm.options")
    assert Path(cwd, args[args.index("-jar") + 1]).samefile(cp / "app.jar")
    config = (cp / "config/recipe.yaml").as_uri()
    assert f"-Dspring.config.additional-location=optional:{config}" in args
    (cp / "app.jar").write_text("changed after first start")
    assert subprocess.run(command, env=env, capture_output=True).returncode != 0


@pytest.mark.parametrize(
    ("mode", "fault"),
    [
        ("jvm", None),
        ("native", None),
        ("rust", None),
        ("rust", "default-args"),
        ("native", "not-executable"),
        ("native", "outside"),
        ("native", "noncanonical"),
        ("native", "duplicate-server"),
        ("native", "null-artifact"),
        ("native", "unpublished"),
        ("rust", "wrong-manifest"),
        ("rust", "wrong-copy"),
        ("rust", "wrong-args"),
        ("rust", "invalid-args"),
        ("rust", "external-args"),
        ("rust", "extra"),
        ("rust", "linked"),
    ],
)
def test_rootless_distribution_by_runtime(session_home, tmp_path, mode, fault):
    """Model RecipeEvidence and stage-control-plane-rootfs.sh without publishing."""
    import hashlib
    import sys

    home, env = session_home
    output = tmp_path / "distribution"
    cp = output / "control-plane"
    modules = ["build-metadata", "containerd-deployment-provider"]
    server = {
        "kind": "control-plane",
        "name": "control-plane",
        "sdk": "rust" if mode == "rust" else "java",
        "mode": mode,
        "artifact": None if fault == "null-artifact" else "control-plane/",
        "image": {"status": "built" if fault == "unpublished" else "published"},
    }
    config = (cp / "config/recipe.yaml").as_uri()
    files = {"config/recipe.yaml": "nanofaas: {}"}
    if mode == "jvm":
        files.update(
            {"app.jar": "jar", "jvm.options": "", "launch.args": '"-jar"\n"app.jar"\n'}
        )
        program = cp / "app.jar"
        command = [
            "java",
            "--enable-native-access=ALL-UNNAMED",
            f"-Duser.home={home}",
            f"@{cp / 'jvm.options'}",
            f"-Dspring.config.additional-location=optional:{config}",
            "-jar",
            str(program),
        ]
    elif mode == "native":
        files.update({"application": "binary", "libjava.so": "library"})
        program = cp / "application"
        command = [
            str(program),
            f"-Dspring.config.additional-location=optional:{config}",
        ]
    else:
        program = cp / "nanofaas-control-plane"
        identity = {
            "profile": "release",
            "target": "aarch64-unknown-linux-gnu",
            "sourceCommit": "a" * 40,
            "lockfileSha256": "b" * 64,
            "binarySha256": hashlib.sha256(b"binary").hexdigest(),
        }
        server["rust"] = {
            "manifest": "control-plane/artifact-manifest.json",
            **identity,
        }
        manifest = {
            "schemaVersion": 1,
            **identity,
            "requestedModules": modules,
            "effectiveModules": [] if fault == "wrong-manifest" else modules,
        }
        args = [
            "--listen=0.0.0.0:8080",
            "--management-listen=0.0.0.0:8081",
            "one argument",
        ]
        if fault == "external-args":
            args = ["@/app/launch-args.json"]
        encoded = json.dumps([3] if fault == "invalid-args" else args)
        files = {
            "artifact-manifest.json": json.dumps(manifest),
            "nanofaas-control-plane": "binary",
            ".dockerignore": "*\n!rootfs\n!rootfs/**\n",
            "rootfs/bin/nanofaas": "other" if fault == "wrong-copy" else "binary",
            "rootfs/app/launch-args.json": "[]" if fault == "wrong-args" else encoded,
            "rootfs/etc/ssl/certs/ca-certificates.crt": "certificates",
            "rootfs/lib/aarch64-linux-gnu/libc.so.6": "libc",
            "rootfs/lib/ld-linux-aarch64.so.1": "loader",
        }
        (cp / "rootfs/data").mkdir(parents=True)
        if fault == "default-args":
            files["rootfs/app/launch-args.json"] = json.dumps(
                ["--listen", "0.0.0.0:8080", "--management-listen", "0.0.0.0:8081"]
            )
            args = []
        else:
            files["launch-args.json"] = encoded
        command = [str(program), *args]
    entries = []
    for name, body in files.items():
        path = cp / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(body)
        entries.append(
            {
                "path": f"control-plane/{name}",
                "sha256": hashlib.sha256(body.encode()).hexdigest(),
            }
        )
    if mode != "jvm" and fault != "not-executable":
        program.chmod(0o755)
    if mode == "rust":
        (cp / "rootfs/bin/nanofaas").chmod(0o755)
    if fault == "outside":
        (output / "libjava.so").write_text("library")
        entries[-1]["path"] = "control-plane/../libjava.so"
    if fault == "noncanonical":
        entries[-1]["path"] = "control-plane/./libjava.so"
    if fault == "extra":
        (cp / "rootfs/app/unlisted").write_text("extra")
    if fault == "linked":
        (cp / "rootfs/lib").rename(tmp_path / "lib")
        (cp / "rootfs/lib").symlink_to(tmp_path / "lib")
    server["files"] = entries
    report = {
        "schemaVersion": 2,
        "modules": modules,
        "components": [server] * (2 if fault == "duplicate-server" else 1),
    }
    raw = json.dumps(report).encode()
    (output / "distribution.json").write_bytes(raw)
    launcher = SESSION.parent / "distribution_launcher.py"
    digest = hashlib.sha256(raw).hexdigest()
    runtime = tmp_path / "runtime/containerd-rootless"
    runtime.mkdir(parents=True)
    (runtime / "child_pid").write_text("42")
    launcher_env = {
        "NANOFAAS_ROOT": str(output),
        "NANOFAAS_PLATFORM_ROOT": str(home),
        "NANOFAAS_CONTROL_PLANE_MODE": mode,
        "NANOFAAS_CONTROL_PLANE_ARTIFACT": str(program),
        "NANOFAAS_CONTROL_PLANE_NATIVE_ARGS": "-Dexample",
        "NANOFAAS_CONTAINERD_BINDHOST": "127.0.0.1",
    }
    settings = {
        "NANOFAAS_CONTAINERD_NAMESPACE": "run123",
        "NANOFAAS_CONTAINERD_CALLBACKURL": "http://10.90.0.1:8080",
        "NANOFAAS_REGISTRY_PATH": str(home / "functions.json"),
        "NANOFAAS_UNKNOWN_SETTING": "must reach the parser",
    }
    env = {
        "PATH": env["PATH"],
        "XDG_RUNTIME_DIR": str(runtime.parent),
        "HOME": str(home),
        **launcher_env,
        **settings,
    }
    enter = tmp_path / "bin/nsenter"
    enter.write_text('#!/bin/sh\nenv | grep "^NANOFAAS_" >&2\nprintf "%s\\n" "$@"\n')
    enter.chmod(0o755)

    def invoke(action):
        return subprocess.run(
            [sys.executable, str(launcher), action, str(output), digest],
            env=env,
            capture_output=True,
            text=True,
        )

    checked = invoke("check")
    if fault not in (None, "default-args"):
        assert checked.returncode != 0
        assert "invalid distribution" in checked.stderr
        return
    assert checked.returncode == 0, checked.stderr
    started = invoke("run")
    assert started.returncode == 0, started.stderr
    received = dict(line.split("=", 1) for line in started.stderr.splitlines())
    assert received == (settings if mode == "rust" else settings | launcher_env)
    assert started.stdout.splitlines() == [
        "-t",
        "42",
        "-U",
        "--preserve-credentials",
        "-n",
        "-m",
        "--",
        *command,
    ]
    (cp / next(reversed(files))).write_text("tampered")
    assert invoke("run").returncode != 0


@pytest.mark.parametrize("executable", [True, False])
def test_direct_service_uses_separate_platform_checkout(
    session_home, tmp_path, executable
):
    home, env = session_home
    repo = tmp_path / "repo"
    repo.mkdir()
    platform = tmp_path / "platform"
    assets = platform / "deploy/containerd-rootless"
    assets.mkdir(parents=True)
    launcher = assets / "start-control-plane.sh"
    launcher.touch(mode=0o755 if executable else 0o644)
    (assets / "nanofaas.service").write_text(
        "[Service]\nWorkingDirectory=@NANOFAAS_ROOT@\nEnvironmentFile=@NANOLAB_ENV_FILE@\n"
        "ExecStart=@NANOFAAS_PLATFORM_ROOT@/deploy/containerd-rootless/start-control-plane.sh\n"
    )
    script = tmp_path / "session.sh"
    script.write_bytes(SESSION.read_bytes())
    (tmp_path / "provision.sh").write_text("#!/bin/sh\nexit 0\n")
    result = subprocess.run(
        ["bash", str(script), "control-start", "run123", str(repo)],
        env=env | {"NANOFAAS_PLATFORM_ROOT": str(platform)},
        capture_output=True,
        text=True,
    )
    unit = home / ".config/systemd/user/nanofaas-run123.service"
    if not executable:
        assert result.returncode != 0 and not unit.exists()
        assert "executable" in result.stderr
        return
    assert result.returncode == 0, result.stderr
    service = unit.read_text()
    assert f"WorkingDirectory={repo}" in service
    assert f"ExecStart={launcher}" in service
    assert "@" not in service
