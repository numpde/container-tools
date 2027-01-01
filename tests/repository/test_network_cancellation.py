#!/usr/bin/env python3
"""Cancellation owns container identity before any acquisition process starts."""

from tools.container_guard import require_container

require_container()

import os
import shutil
import signal
import subprocess
import sys
import tempfile
import time
import unittest
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path

ENGINE_STUB = r"""#!/bin/bash
set -eu
if [[ $# -lt 5 || "$1" != --config || -z "$2" || "$3" != --host || "$4" != unix:///var/run/docker.sock ]]; then
    exit 97
fi
shift 4
operation=$1
shift
printf '%s\n' "$operation $*" >> "$ENGINE_STATE/events"
case "$operation" in
  image) exit 0 ;;
  inspect) printf 'true\n'; exit ;;
  logs) exit ;;
  create|run)
    while [[ "$1" != --cidfile ]]; do shift; done
    receipt=$2
    kind=${receipt##*/}
    kind=${kind%.cid}
    if [[ "$kind" == proxy ]]; then
      identifier=$(printf 'c%.0s' {1..64})
    else
      identifier=$(printf 'd%.0s' {1..64})
    fi
    printf '%s\n' "${receipt%/*}" > "$ENGINE_STATE/scratch"
    recorded=$identifier
    returned=$identifier
    if [[ "$kind" == "${ALTER_IDENTITY:-}" ]]; then
      recorded=${RECORDED_ID-$identifier}
      returned=${RETURNED_ID-$identifier}
    fi
    if [[ "$kind" == "${CID_NUL_PHASE:-}" ]]; then
      printf '%s\0' "$recorded" > "$receipt"
    elif [[ -v CID_NO_LF_PHASE && "$kind" == "$CID_NO_LF_PHASE" ]]; then
      printf '%s' "$recorded" > "$receipt"
    else
      printf '%s\n' "$recorded" > "$receipt"
    fi
    if [[ "$kind" == proxy ]]; then
      printf '12345\n' > "${receipt%/*}/ready/port"
    fi
    printf '%s\n' "$returned"
    if [[ "$kind" == "${DELAY_IDENTITY:-}" ]]; then
      # Numeric metadata cancellation kills the unfinished client. Complete
      # identity receipts can still precede its successful return.
      : > "$ENGINE_STATE/delaying"
      while :; do sleep 60; done
    fi
    if [[ "$operation" == run && "$kind" == worker ]]; then
      while [[ ! -f "$ENGINE_STATE/removed-worker" ]]; do sleep 0.01; done
    fi
    ;;
  start)
    case "${!#}" in
      $(printf 'c%.0s' {1..64})) kind=proxy ;;
      $(printf 'd%.0s' {1..64})) kind=worker ;;
      *) exit 97 ;;
    esac
    : > "$ENGINE_STATE/started-$kind"
    if [[ "$kind" == worker ]]; then
      if [[ -n "${ALTER_STARTED_RECEIPT:-}" ]]; then
        scratch=$(<"$ENGINE_STATE/scratch")
        case "$ALTER_STARTED_RECEIPT" in
          missing) rm -- "$scratch/worker.cid" ;;
          malformed) printf 'foreign-container\n' > "$scratch/worker.cid" ;;
        esac
        printf '%s\n' "$$" > "$ENGINE_STATE/attach.pid"
        : > "$ENGINE_STATE/receipt-changed"
      fi
      if [[ -n "${WORKER_STATUS+x}" ]]; then exit "$WORKER_STATUS"; fi
      while [[ ! -f "$ENGINE_STATE/removed-worker" ]]; do sleep 0.01; done
    fi
    ;;
  ps)
    if [[ -v FAILED_INVENTORY ]]; then echo private-cause >&2; exit 21; fi
    if [[ -v REMOVE_STATUS || -v LIVE_AFTER_REMOVAL ]]; then printf 'd%.0s' {1..64}; printf '\n'; fi
    ;;
  rm)
    case "${!#}" in
      $(printf 'c%.0s' {1..64})) kind=proxy ;;
      $(printf 'd%.0s' {1..64})) kind=worker ;;
      *) exit 97 ;;
    esac
    if [[ -n "${REMOVE_STATUS+x}" ]]; then exit "$REMOVE_STATUS"; fi
    : > "$ENGINE_STATE/removed-$kind"
    if [[ -v LOST_REMOVE_REPLY && $kind == worker ]]; then echo private-cause >&2; exit 9; fi
    ;;
  *) exit 3 ;;
esac
"""


@contextmanager
def acquisition_process(**fixture_settings: str) -> Iterator[tuple[Path, subprocess.Popen[str]]]:
    """Keep the fake engine alive until the launcher has joined its native clients."""
    with tempfile.TemporaryDirectory() as fixture_directory:
        engine_state = Path(fixture_directory)
        binary = engine_state / "bin"

        binary.mkdir()
        (binary / "docker").symlink_to(Path(__file__).resolve())

        launcher_environment = {
            **os.environ,
            "CONTAINER_TOOLS_SELECTED_DOCKER_ENDPOINT": "unix:///var/run/docker.sock",
            "DOCKER_CONTEXT_INPUT_ORIGIN": "command line",
            "DOCKER_CONTEXT_INPUT": "default",
            "NETWORK_INTERFACE_INPUT": "lo",
            "ENGINE_STATE": str(engine_state),
            "PATH": str(binary) + ":" + os.environ["PATH"],
            "PYTHONPATH": str(Path.cwd()),
            **fixture_settings,
        }

        with subprocess.Popen(
            ["bash", "tools/docker.sh", "run", "--proxy-user", f"{os.getuid()}:{os.getgid()}", "--pull", "never", "inert-image"],
            env=launcher_environment,
            text=True,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            start_new_session=True,
        ) as launcher:
            try:
                yield (engine_state, launcher)
            finally:
                # Killing the launcher first leaves a separate client group holding its pipes.
                if launcher.poll() is None:
                    launcher.terminate()
                    try:
                        launcher.communicate(timeout=3)
                    except subprocess.TimeoutExpired:
                        launcher.kill()
                        raise

                if (engine_state / "scratch").exists():
                    receipt_directory = Path((engine_state / "scratch").read_text().strip())
                    if receipt_directory.exists():
                        shutil.rmtree(receipt_directory)


class NetworkCancellationTests(unittest.TestCase):
    def test_unadmitted_started_worker_receipt_retires_owned_attach_without_container_removal(self):
        for receipt in ("missing", "malformed"):
            with self.subTest(receipt=receipt), acquisition_process(ALTER_STARTED_RECEIPT=receipt) as (engine_state, launcher):
                deadline = time.monotonic() + 5
                while not (engine_state / "receipt-changed").exists() and time.monotonic() < deadline:
                    time.sleep(0.01)
                if not (engine_state / "receipt-changed").exists() and launcher.poll() is not None:
                    _stdout, stderr = launcher.communicate(timeout=3)
                    self.fail(f"Attach fixture stopped before receipt mutation: {stderr}")
                self.assertTrue((engine_state / "receipt-changed").exists())
                attach_pid = int((engine_state / "attach.pid").read_text())
                os.kill(attach_pid, 0)
                launcher.send_signal(signal.SIGTERM)
                _stdout, stderr = launcher.communicate(timeout=3)
                self.assertEqual(143, launcher.returncode, msg=stderr)
                self.assertEqual("", stderr)
                self.assertEqual(
                    ["rm --force " + "c" * 64],
                    [event for event in (engine_state / "events").read_text().splitlines() if event.startswith("rm ")],
                )
                with self.assertRaises(ProcessLookupError):
                    os.kill(attach_pid, 0)
                receipt_directory = Path((engine_state / "scratch").read_text().strip())
                self.assertTrue(receipt_directory.exists())

    def test_term_during_identity_creation_removes_only_valid_receipted_containers(self):
        proxy_id = "c" * 64
        worker_id = "d" * 64
        remove_proxy = "rm --force " + proxy_id
        remove_worker = "rm --force " + worker_id
        repeated_id = {"ALTER_IDENTITY": "worker", "RECORDED_ID": proxy_id, "RETURNED_ID": proxy_id}

        for phase, receipt_fault, cid_contents, stdout, expected_removals in (
            ("proxy", {}, proxy_id + "\n", proxy_id, [remove_proxy]),
            ("worker", {}, worker_id + "\n", worker_id, [remove_worker, remove_proxy]),
            ("proxy", {"CID_NO_LF_PHASE": "proxy"}, proxy_id, proxy_id, [remove_proxy]),
            ("worker", {"CID_NO_LF_PHASE": "worker"}, worker_id, worker_id, [remove_worker, remove_proxy]),
            ("proxy", {"CID_NUL_PHASE": "proxy", "ALTER_IDENTITY": "proxy", "RETURNED_ID": ""}, proxy_id + "\0", "", []),
            ("worker", {"CID_NUL_PHASE": "worker", "ALTER_IDENTITY": "worker", "RETURNED_ID": ""}, worker_id + "\0", "", [remove_proxy]),
            ("worker", repeated_id, proxy_id + "\n", proxy_id, [remove_proxy]),
        ):
            with (
                self.subTest(phase=phase, receipt_fault=receipt_fault),
                acquisition_process(DELAY_IDENTITY=phase, **receipt_fault) as (engine_state, launcher),
            ):
                expected_cid = cid_contents.encode()
                expected_stdout = (stdout + "\n").encode()
                deadline = time.monotonic() + 5
                while not (engine_state / "delaying").exists() and time.monotonic() < deadline:
                    time.sleep(0.01)
                self.assertTrue((engine_state / "delaying").exists())
                receipt_directory = Path((engine_state / "scratch").read_text().strip())
                self.assertEqual(expected_cid, (receipt_directory / f"{phase}.cid").read_bytes())
                self.assertEqual(expected_stdout, (receipt_directory / f"{phase}-create/stdout").read_bytes())
                self.assertFalse((engine_state / f"started-{phase}").exists())
                launcher.send_signal(signal.SIGTERM)
                try:
                    _stdout, stderr = launcher.communicate(timeout=3)
                except subprocess.TimeoutExpired:
                    self.fail("Cancellation waited for an unidentified running worker instead of removing it")
                self.assertEqual(143, launcher.returncode, msg=stderr)
                engine_commands = (engine_state / "events").read_text().splitlines()

                self.assertEqual(expected_removals, [engine_command for engine_command in engine_commands if engine_command.startswith("rm ")], msg=stderr)
                self.assertEqual("", stderr)
                self.assertFalse((engine_state / f"started-{phase}").exists())
                receipt_directory = Path((engine_state / "scratch").read_text().strip())
                # A cancelled create returns nonzero. Its private evidence
                # remains even after every admitted container was removed.
                self.assertFalse(receipt_directory.is_symlink())
                self.assertTrue(receipt_directory.is_dir())
                self.assertEqual(0o700, receipt_directory.stat().st_mode & 0o777)
                self.assertEqual(expected_cid, (receipt_directory / f"{phase}.cid").read_bytes())
                self.assertEqual(expected_stdout, (receipt_directory / f"{phase}-create/stdout").read_bytes())


class ContainerIdentityTests(unittest.TestCase):
    """Only an admitted exact container identity can authorize native effects."""

    def operation(self, additions):
        with acquisition_process(**({"WORKER_STATUS": "0"} | additions)) as (engine_state, launcher):
            (stdout, stderr) = launcher.communicate(timeout=5)
            result = subprocess.CompletedProcess(launcher.args, launcher.returncode, stdout, stderr)
            events = (engine_state / "events").read_text().splitlines()
            receipt_directory = Path((engine_state / "scratch").read_text().strip())

            return (result, events, receipt_directory.exists())

    def assert_identity_rejected(self, phase, returned, recorded, *, receipt_additions=None):
        # silent-defaults: allow-contract -- Omitted receipt additions use the supplied identity bytes unchanged; selected additions inject a distinct receipt fault; proof=tests/repository/test_network_cancellation.py::ContainerIdentityTests.test_nul_bearing_cid_receipts_never_authorize_start_or_removal
        result, events, retained = self.operation(
            {
                "ALTER_IDENTITY": phase,
                "RETURNED_ID": returned,
                "RECORDED_ID": recorded,
                **(receipt_additions or {}),
            }
        )
        self.assertEqual(2, result.returncode, msg=result.stderr)
        self.assertIn("matching its CID file", result.stderr)
        effects = [event for event in events if event.startswith(("start ", "rm "))]
        # silent-defaults: allow-contract -- Rejected proxy identity permits no effects; worker rejection permits only the already admitted proxy start and removal; proof=tests/repository/test_network_cancellation.py::ContainerIdentityTests.test_malformed_returned_and_recorded_identities_never_authorize_effects
        expected = [] if phase == "proxy" else ["start " + "c" * 64, "rm --force " + "c" * 64]
        self.assertEqual(expected, effects)
        self.assertTrue(retained, msg="Unadmitted container identity discarded its creation evidence")

    def test_malformed_returned_and_recorded_identities_never_authorize_effects(self):
        for phase in ("proxy", "worker"):
            for identity in ("foreign-container", "C" * 64, "c" * 63, "", "c" * 64 + "\n" + "d" * 64):
                with self.subTest(phase=phase, identity=identity):
                    self.assert_identity_rejected(phase, identity, identity)

    def test_conflicting_full_ids_never_authorize_start_or_removal(self) -> None:
        """A worker ID must match its CID and differ from the already running proxy."""
        self.assert_identity_rejected("worker", "c" * 64, "c" * 64)

        for phase, returned in (("proxy", "c" * 64), ("worker", "d" * 64)):
            with self.subTest(phase=phase):
                self.assert_identity_rejected(phase, returned, "e" * 64)

    def test_malformed_cid_file_cannot_authorize_returned_id_effects(self):
        for phase, returned in (("proxy", "c" * 64), ("worker", "d" * 64)):
            for recorded in ("foreign-container", returned + "\n"):
                with self.subTest(phase=phase, recorded=recorded):
                    self.assert_identity_rejected(phase, returned, recorded)

    def test_nul_bearing_cid_receipts_never_authorize_start_or_removal(self):
        for phase, identifier in (("proxy", "c" * 64), ("worker", "d" * 64)):
            with self.subTest(phase=phase):
                self.assert_identity_rejected(phase, identifier, identifier, receipt_additions={"CID_NUL_PHASE": phase})

    def test_valid_ids_preserve_worker_status_start_and_removal_order(self):
        result, events, retained = self.operation({"WORKER_STATUS": "7"})
        self.assertEqual(7, result.returncode, msg=result.stderr)
        self.assertEqual(
            [
                "start " + "c" * 64,
                "start --attach " + "d" * 64,
                "rm --force " + "d" * 64,
                "rm --force " + "c" * 64,
            ],
            [event for event in events if event.startswith(("start ", "rm "))],
        )
        self.assertFalse(retained)

    def test_removal_requires_confirmed_absence_before_releasing_inputs(self) -> None:
        for inventory_fault in ("LIVE_AFTER_REMOVAL", "FAILED_INVENTORY"):
            with self.subTest(inventory_fault=inventory_fault):
                (acquisition, docker_calls, retained_receipts) = self.operation({inventory_fault: "1"})

                self.assertEqual(1, acquisition.returncode, msg=acquisition.stderr)
                self.assertTrue(retained_receipts)
                self.assertNotIn("private-cause", acquisition.stderr)
                self.assertIn("Cannot confirm acquisition container absence", acquisition.stderr)
                self.assertEqual("ps", docker_calls[-1].split()[0])

    def test_lost_remove_reply_releases_only_after_empty_inventory(self) -> None:
        for (worker_status, expected_exit_status) in (("0", 1), ("7", 7)):
            with self.subTest(worker_status=worker_status):
                (acquisition, docker_calls, retained_receipts) = self.operation({"WORKER_STATUS": worker_status, "LOST_REMOVE_REPLY": "1"})

                self.assertEqual(expected_exit_status, acquisition.returncode, msg=acquisition.stderr)
                self.assertFalse(retained_receipts)
                self.assertIn("status 9", acquisition.stderr)
                self.assertIn("absence confirmed", acquisition.stderr)
                self.assertNotIn("private-cause", acquisition.stderr)
                self.assertEqual(1, docker_calls.count("rm --force " + "d" * 64))
                self.assertEqual("ps --all --quiet --no-trunc --filter id=" + "d" * 64 + " --filter id=" + "c" * 64, docker_calls[-1])

    def test_failed_retirement_preserves_worker_failure_and_creation_evidence(self):
        result, events, retained = self.operation({"WORKER_STATUS": "7", "REMOVE_STATUS": "9"})
        self.assertEqual(7, result.returncode, msg=result.stderr)
        self.assertIn("worker removal", result.stderr)
        self.assertIn("proxy removal", result.stderr)
        self.assertTrue(retained)
        self.assertEqual(
            [
                "rm --force " + "d" * 64,
                "rm --force " + "c" * 64,
            ],
            [event for event in events if event.startswith("rm ")],
        )


if __name__ == "__main__":
    if Path(sys.argv[0]).name == "docker":
        # The executable target is the read-only test source, as in
        # test_docker_client.py. Scratch remains noexec; execv preserves the
        # admitted native CLI PID while Bash runs the existing finite grammar.
        os.execv("/bin/bash", ["bash", "-euc", ENGINE_STUB, "bash", *sys.argv[1:]])
    unittest.main()
