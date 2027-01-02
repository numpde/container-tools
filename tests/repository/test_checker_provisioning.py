"""Check the maintained preparation caller, source identity, and image contents."""

from tools.container_guard import require_container

require_container()

import importlib.metadata
import os
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path

from tests.repository.quality.sources import ROOT


class CheckerProvisioningTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        for name in ("tools", "requirements", "containers"):
            shutil.copytree(ROOT / name, self.root / name)
        shutil.copyfile(ROOT / "Makefile", self.root / "Makefile")
        self.record = self.root / "arguments"
        self.environment = os.environ | {"PROVISION_ARGUMENTS": str(self.record), "PATH": f"{ROOT / 'tests/repository/fixtures/docker-context'}:{os.environ['PATH']}"}

    def shell(self, source):
        return subprocess.run(
            ["bash", "-eu", "-o", "pipefail", "-c", source, "bash", str(self.root)],
            capture_output=True, text=True, check=False,
        )

    def invoke_make(self, target, *, wheelhouse, interface):
        arguments = ["make", "--no-print-directory", target, "DOCKER_CONTEXT=default"]
        if wheelhouse is not None:
            arguments.append(f"WHEELHOUSE={wheelhouse}")
        if interface is not None:
            arguments.append(f"NETWORK_INTERFACE={interface}")
        return subprocess.run(arguments, cwd=self.root, env=self.environment, capture_output=True, text=True, check=False)

    def _stub_engine(self) -> None:
        with (self.root / "tools/checker_operation.sh").open("a") as checker_script:
            checker_script.write("""
checker_begin_with_identity() { checker_begin; checker_user=0:0; export CHECKER_PID=$BASHPID; }
docker_client_prepare() { select_docker_context; }
docker_client_cleanup() { echo retired; }
checker_run() { printf '%s\\0' "$@" > "$PROVISION_ARGUMENTS"; }
""")

    def test_network_caller_supplies_worker_grants_and_literal_shared_cache(self):
        self._stub_engine()
        (self.root / "tools/docker.sh").write_text(
            'printf "%s\\0" "$@" > "$PROVISION_ARGUMENTS"\n'
            'printf "%s" "$CONTAINER_TOOLS_SELECTED_DOCKER_ENDPOINT" > "$PROVISION_ARGUMENTS.endpoint"\n'
        )
        cache = self.root / "cache $literal 'quoted'"
        result = self.invoke_make("checks/dependencies/download", wheelhouse=str(cache), interface="lo")
        self.assertEqual(0, result.returncode, msg=result.stderr)
        arguments = self.record.read_bytes().decode().split("\0")[:-1]
        self.assertEqual("unix:///tmp/selected-default.sock", Path(f"{self.record}.endpoint").read_text())
        self.assertEqual(["run", "--proxy-user", "0:0"], arguments[:3])
        self.assertIn(f"type=bind,src={cache},dst=/wheelhouse", arguments)
        self.assertIn("CONTAINER_TOOLS_IN_CONTAINER=1", arguments)
        for flag, value in (("--pull", "never"), ("--user", "0:0"), ("--cap-drop", "ALL"),
                            ("--security-opt", "no-new-privileges:true"), ("--memory", "512m"),
                            ("--memory-swap", "512m"), ("--cpus", "2"), ("--pids-limit", "64")):
            self.assertEqual(value, arguments[arguments.index(flag) + 1])
        self.assertIn("--read-only", arguments)
        self.assertIn("download", arguments)
        self.assertFalse(any("docker.sock" in value for value in arguments))

    def test_idmap_download_requires_a_successful_offline_missing_result(self):
        self._stub_engine()
        (self.root / "tools/docker.sh").write_text('echo "$@" > "$PROVISION_ARGUMENTS.routed"')
        routed = self.root / "arguments.routed"
        with (self.root / "tools/checker_operation.sh").open("a") as checker:
            checker.write('checker_run() { echo "$@" > "$PROVISION_ARGUMENTS"; echo "$CACHE"; return "$STATUS"; }\n')

        for state, status in (("ready", 0), ("missing", 1), ("unknown", 0), ("missing", 0)):
            with self.subTest(state=state, status=status):
                routed.unlink(missing_ok=True)
                self.environment.update(CACHE=state, STATUS=str(status))
                result = self.invoke_make("packages/linux-idmap/download", wheelhouse=".", interface="lo")
                probe = self.record.read_text()
                self.assertIn("--network none", probe)
                self.assertIn("dst=/wheelhouse,readonly", probe)
                self.assertEqual(state == "missing" and status == 0, routed.exists())
                self.assertEqual(state != "unknown" and status == 0, result.returncode == 0, msg=result.stderr)

    def test_download_cancellation_reaches_the_transport_before_checker_cleanup(self) -> None:
        """Signal only the caller so terminal group delivery cannot mask missing forwarding."""
        self._stub_engine()

        with (self.root / "tools/checker_operation.sh").open("a") as checker:
            checker.write("checker_run() { echo missing; }\n")
        (self.root / "tools/docker.sh").write_text("""trap 'echo stopped; exit 143' TERM
kill -TERM "$CHECKER_PID"
sleep 2
""")

        download = self.invoke_make("packages/linux-idmap/download", wheelhouse=".", interface="lo")

        self.assertNotEqual(0, download.returncode)
        self.assertEqual(["stopped", "retired"], download.stdout.splitlines()[-2:], msg=download.stderr)

    def test_offline_check_ignores_network_selector_and_grants_cache_read_only(self):
        self._stub_engine()
        result = self.invoke_make("checks/dependencies/check", wheelhouse=".", interface="missing-interface")
        self.assertEqual(0, result.returncode, msg=result.stderr)
        arguments = self.record.read_bytes().decode().split("\0")[:-1]
        self.assertEqual(["60", "--network", "none"], arguments[:3])
        self.assertEqual("0:0", arguments[arguments.index("--user") + 1])
        self.assertIn(f"type=bind,src={self.root},dst=/wheelhouse,readonly", arguments)

    def test_explicit_empty_and_environment_only_selectors_do_not_authorize_acquisition(self):
        self.environment |= {"WHEELHOUSE": str(self.root), "WHEELHOUSE_INPUT": str(self.root),
                             "WHEELHOUSE_INPUT_ORIGIN": "command line", "NETWORK_INTERFACE_INPUT": "lo"}
        for wheelhouse, interface in (("", "lo"), (None, "lo"), (str(self.root), ""), (str(self.root), "missing-interface")):
            with self.subTest(wheelhouse=wheelhouse, interface=interface):
                result = self.invoke_make("checks/dependencies/download", wheelhouse=wheelhouse, interface=interface)
                self.assertNotEqual(0, result.returncode)
                self.assertFalse(self.record.exists())

    def test_fingerprint_binds_source_bytes_and_modes_and_refuses_missing_inputs(self):
        source = 'root=$1; source "$root/tools/checker_inputs.sh"; checker_fingerprint'
        first = self.shell(source)
        self.assertEqual(0, first.returncode, msg=first.stderr)
        target = self.root / "containers/checker/Dockerfile"
        target.write_text(target.read_text() + "# changed input\n")
        second = self.shell(source)
        self.assertNotEqual(first.stdout, second.stdout)
        target.chmod(0o600)
        self.assertNotEqual(second.stdout, self.shell(source).stdout)
        target.unlink()
        self.assertNotEqual(0, self.shell(source).returncode)

    def test_failed_fingerprint_producer_cannot_publish_partial_digest(self):
        result = self.shell('''root=$1
source "$root/tools/checker_inputs.sh"
sha256sum() {
    if [[ $# != 0 && $2 == tools/base_image.sh ]]; then return 7; fi
    command sha256sum "$@"
}
if fingerprint=$(checker_fingerprint); then exit 99; else exit "$?"; fi
''')
        self.assertEqual(7, result.returncode, msg=result.stderr)

    def test_source_mutation_during_capture_refuses_build_dispatch(self):
        (self.root / "tools/checker_operation.sh").write_text('''checker_begin_with_identity() {
    checker_user=0:0
    operation_directory=$root/probe
    operation_diagnostic=
    mkdir "$operation_directory"
}
checker_run() { touch "$root/dispatched"; }
''')
        result = self.shell('''root=$1
export CONTAINER_TOOLS_SELECTED_DOCKER_ENDPOINT=unix:///tmp/selected-default.sock
export WHEELHOUSE_INPUT=$root WHEELHOUSE_INPUT_ORIGIN='command line'
cp() {
    if [[ $* == *tools/base_image.sh* ]]; then printf '\\n# changed during copy\\n' >> tools/base_image.sh; fi
    command cp "$@"
}
export -f cp
bash "$root/tools/checker.sh" build
''')
        self.assertEqual(2, result.returncode, msg=result.stderr)
        self.assertIn("# changed during copy", (self.root / "tools/base_image.sh").read_text())
        self.assertFalse((self.root / "dispatched").exists())

    def test_identity_probe_requires_one_exact_running_container(self) -> None:
        """Use the first real mapping so the fixture works with rootless and rootful checkers."""

        identity_check = self.shell(r"""
root=$1
source "$root/tools/checker_operation.sh"
docker_client_prepare() { :; }
docker_client_cleanup() { :; }
checker_create() { printf -v operation_container '%064d' 1; }
checker_metadata() { printf '%s %s true%b\n' "$operation_container" "$$" "$suffix" > "$1"; }
read -r inside_uid outside_uid _ < /proc/$$/uid_map
read -r inside_gid outside_gid _ < /proc/$$/gid_map
for suffix in '' '\0' '\nextra'; do
    status=0
    (checker_begin_with_identity inert "$outside_uid" "$outside_gid" && [[ $checker_user == "$inside_uid:$inside_gid" ]]) || status=$?
    echo "$status"
done
checker_metadata() { [[ $2 == start ]] || return 143; }
checker_begin_with_identity inert "$outside_uid" "$outside_gid"
""")

        self.assertEqual(143, identity_check.returncode, msg=identity_check.stderr)
        self.assertEqual(["0", "2", "2"], identity_check.stdout.splitlines())
        self.assertEqual(2, identity_check.stderr.count("Expected one running identity probe"))

    def test_image_admission_requires_matching_exact_metadata_and_preserves_cancellation(self):
        for scenario, expected in (("valid", 0), ("wrong-label", 2), ("nul", 2), ("cancelled", 143), ("missing", 1)):
            with self.subTest(scenario=scenario):
                result = self.shell('''root=$1
source "$root/tools/checker_inputs.sh"
operation_directory=$root
operation_diagnostic=
identifier=sha256:aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa
fingerprint=bbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbb
checker_metadata() {
    local label=$fingerprint
    if [[ SCENARIO == wrong-label ]]; then label=aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa; fi
    if [[ SCENARIO == nul ]]; then printf '%s %s\\0\\n' "$identifier" "$label" > "$1"
    else printf '%s %s\\n' "$identifier" "$label" > "$1"; fi
    if [[ SCENARIO == cancelled ]]; then return 143; fi
    if [[ SCENARIO == missing ]]; then return 1; fi
}
if checker_admit_image "$fingerprint"; then [[ $checker_image == "$identifier" ]]; else exit "$?"; fi
'''.replace("SCENARIO", scenario))
                self.assertEqual(expected, result.returncode, msg=result.stderr)

    def test_owned_checker_provides_make_without_ruff(self):
        self.assertIsNotNone(shutil.which("make"))
        self.assertIsNone(shutil.which("ruff"))
        with self.assertRaises(importlib.metadata.PackageNotFoundError):
            importlib.metadata.distribution("ruff")
