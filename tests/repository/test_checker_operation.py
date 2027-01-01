"""Fault the production cleanup owner with an offline engine protocol fixture."""

from tools.container_guard import require_container

require_container()

import os
import shutil
import signal
import subprocess
import tempfile
import time
import unittest
from pathlib import Path

from tests.repository.quality.sources import ROOT


class CheckerOperationTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.directory = Path(temporary.name)
        self.engine = self.directory / "engine.sh"
        self.engine.write_text('''set -eu
printf '%s\\n' "$1" >> "$PROBE_CALLS"
identifier=aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa
case "$1" in
    create)
        [[ $2 == --label ]]
        printf '%s\\n' "${3#*=}" > "$PROBE_REPORT.label"
        shift
        while [[ $1 != --cidfile ]]; do shift; done
        if [[ $2 == */container-2.cid && $PROBE_SCENARIO == two-grants ]]; then identifier=${identifier//a/c}; fi
        printf '%s' "$identifier" > "$2"
        printf '%s\\n' "$2" > "$PROBE_STATE"
        if [[ $PROBE_SCENARIO == no-create-output ]]; then exit 7; fi
        printf '%s\\n' "$identifier"
        if [[ $PROBE_SCENARIO == uncertain-create ]]; then exit 7; fi
        if [[ $2 == */container-2.cid && $PROBE_SCENARIO == interrupted-duplicate ]]; then exit 143; fi
        ;;
    start)
        if [[ $PROBE_SCENARIO == changed-cid ]]; then
            printf '%s' "${identifier//a/b}" > "$(cat "$PROBE_STATE")"
        fi
        if [[ $PROBE_SCENARIO == primary-failure ]]; then exit 23; fi
        if [[ $PROBE_SCENARIO == attachment-timeout ]]; then sleep 5; fi
        ;;
    inspect)
        [[ $2 == --format && $3 == '{{.Id}} {{index .Config.Labels "org.container-tools.operation"}}' ]]
        if [[ $PROBE_SCENARIO == missing-id ]]; then exit 0; fi
        label=$(cat "$PROBE_REPORT.label")
        if [[ $PROBE_SCENARIO == wrong-label ]]; then label=another-operation; fi
        if [[ $PROBE_SCENARIO == malformed-owner ]]; then printf '%s %s\\0\\n' "$identifier" "$label"; exit; fi
        for admitted in "${@:4}"; do printf '%s %s\\n' "$admitted" "$label"; done
        ;;
    ps)
        if [[ $PROBE_SCENARIO == omitted-* ]]; then
            if [[ $6 == label=* ]]; then exit 0; fi
            [[ $6 == "id=$identifier" ]]
        fi
        if [[ $PROBE_SCENARIO == foreign-id ]]; then printf '%s\\n' "${identifier//a/b}"; fi
        if [[ $PROBE_SCENARIO == enumeration-failure ]]; then echo private-cause >&2; exit 19; fi
        if [[ $PROBE_SCENARIO == malformed-list ]]; then printf '%s\\0\\n' "$identifier"; exit; fi
        if [[ -e $PROBE_STATE ]]; then printf '%s\\n' "$identifier"; fi
        ;;
    rm)
        printf '%s\\n' "${@:4}" >> "$PROBE_REPORT.removed"
        touch "$PROBE_CLEANUP_READY"
        if [[ $PROBE_SCENARIO == repeated-signals ]]; then sleep 1; fi
        case "$PROBE_SCENARIO" in
            residue|primary-failure) exit 0 ;;
            omitted-failure) exit 9 ;;
            omitted-success) exit 0 ;;
            lost-remove-reply) rm -- "$PROBE_STATE"; echo private-cause >&2; exit 9 ;;
            *) rm -- "$PROBE_STATE" ;;
        esac
        ;;
    *) exit 99 ;;
esac
''')
        self.environment = os.environ | {
            "PROBE_CALLS": str(self.directory / "calls"),
            "PROBE_STATE": str(self.directory / "state"),
            "PROBE_REPORT": str(self.directory / "report"),
            "PROBE_CLEANUP_READY": str(self.directory / "ready"),
            "PROBE_ENGINE": str(self.engine),
            "CONTAINER_TOOLS_SELECTED_DOCKER_ENDPOINT": "unix:///var/run/docker.sock",
            "DOCKER_CONTEXT_INPUT_ORIGIN": "command line",
            "DOCKER_CONTEXT_INPUT": "default",
        }

    def invocation(self, scenario):
        script = '''set -euo pipefail
root=$1
source "$root/tools/checker_operation.sh"
checker_begin
printf '%s\\n' "$operation_directory" "$docker_client_directory" > "$PROBE_REPORT"
engine=(bash "$PROBE_ENGINE")
if [[ $PROBE_SCENARIO == unknown-retirement ]]; then
    inference_retirement_confirmed=false
    checker_call 'forbidden dispatch' 1 stdio true
fi
budget=10
if [[ $PROBE_SCENARIO == attachment-timeout ]]; then budget=1; fi
if [[ $PROBE_SCENARIO == two-grants || $PROBE_SCENARIO == *-duplicate ]]; then checker_run "$budget" inert-image; fi
checker_run "$budget" inert-image
'''
        return ["bash", "-c", script, "bash", str(ROOT)], self.environment | {"PROBE_SCENARIO": scenario}

    def owned_paths(self):
        paths = [Path(line) for line in (self.directory / "report").read_text().splitlines()]
        for path in paths:
            self.assertEqual(Path("/tmp"), path.parent)
            self.addCleanup(shutil.rmtree, path, ignore_errors=True)
        return paths

    def run_probe(self, scenario):
        (self.directory / "calls").unlink(missing_ok=True)
        (self.directory / "report.removed").unlink(missing_ok=True)

        command, environment = self.invocation(scenario)
        return subprocess.run(command, env=environment, capture_output=True, text=True, timeout=15, check=False)

    def test_success_removes_owned_containers_before_temporary_inputs(self):
        result = self.run_probe("success")
        self.assertEqual(0, result.returncode, msg=result.stderr)
        self.assertEqual(["create", "start", "inspect", "rm", "ps", "ps"], (self.directory / "calls").read_text().splitlines())
        self.assertTrue(all(not path.exists() for path in self.owned_paths()))

    def test_residue_after_successful_removal_retains_inputs(self) -> None:
        for scenario in ("residue", "malformed-list"):
            with self.subTest(scenario=scenario):
                result = self.run_probe(scenario)
                self.assertEqual(2, result.returncode, msg=result.stderr)
                self.assertTrue(all(path.is_dir() for path in self.owned_paths()))
                self.assertIn("Retained operation", result.stderr)

    def test_failed_inventory_keeps_the_private_cause_after_removal(self) -> None:
        checker_run = self.run_probe("enumeration-failure")
        (operation_directory, client_directory) = self.owned_paths()

        self.assertEqual(2, checker_run.returncode, msg=checker_run.stderr)
        self.assertIn("status 19", checker_run.stderr)
        self.assertNotIn("private-cause", checker_run.stderr)
        self.assertEqual("private-cause\n", (operation_directory / "residue.stderr").read_text())
        self.assertTrue(client_directory.is_dir())

    def test_an_extra_label_match_does_not_authorize_another_container(self) -> None:
        checker_run = self.run_probe("foreign-id")

        self.assertEqual(2, checker_run.returncode, msg=checker_run.stderr)
        self.assertTrue(all(owned_directory.is_dir() for owned_directory in self.owned_paths()))
        self.assertEqual(["a" * 64], (self.directory / "report.removed").read_text().splitlines())

    def test_removal_requires_the_original_receipt_and_exact_owner(self) -> None:
        for ownership_fault in ("missing-id", "changed-cid", "wrong-label", "malformed-owner"):
            with self.subTest(ownership_fault=ownership_fault):
                checker_run = self.run_probe(ownership_fault)

                self.assertEqual(2, checker_run.returncode, msg=checker_run.stderr)
                self.assertTrue(all(owned_directory.is_dir() for owned_directory in self.owned_paths()))
                self.assertFalse((self.directory / "report.removed").exists())

    def test_two_independent_containers_are_checked_and_retired_together(self) -> None:
        checker_run = self.run_probe("two-grants")

        self.assertEqual(0, checker_run.returncode, msg=checker_run.stderr)
        self.assertEqual(["a" * 64, "c" * 64], (self.directory / "report.removed").read_text().splitlines())

        self.assertEqual(
            ["create", "start", "create", "start", "inspect", "rm", "ps", "ps"],
            (self.directory / "calls").read_text().splitlines(),
        )

        self.assertTrue(all(not owned_directory.exists() for owned_directory in self.owned_paths()))

    def test_lost_remove_reply_keeps_failure_and_releases_confirmed_inputs(self) -> None:
        checker_run = self.run_probe("lost-remove-reply")

        self.assertEqual(2, checker_run.returncode, msg=checker_run.stderr)
        self.assertIn("status 9", checker_run.stderr)
        self.assertIn("absence confirmed", checker_run.stderr)
        self.assertNotIn("private-cause", checker_run.stderr)
        self.assertEqual(["create", "start", "inspect", "rm", "ps", "ps"], (self.directory / "calls").read_text().splitlines())
        self.assertTrue(all(not owned_directory.exists() for owned_directory in self.owned_paths()))

    def test_missing_label_match_cannot_hide_a_surviving_container(self) -> None:
        for removal_reply in ("omitted-success", "omitted-failure"):
            with self.subTest(removal_reply=removal_reply):
                checker_run = self.run_probe(removal_reply)

                self.assertEqual(2, checker_run.returncode, msg=checker_run.stderr)
                self.assertIn("by-id", checker_run.stderr)
                self.assertTrue(all(owned_directory.is_dir() for owned_directory in self.owned_paths()))
                self.assertEqual(["a" * 64], (self.directory / "report.removed").read_text().splitlines())

    def test_primary_failure_survives_cleanup_failure(self):
        result = self.run_probe("primary-failure")
        self.assertEqual(23, result.returncode, msg=result.stderr)
        self.assertTrue(all(path.is_dir() for path in self.owned_paths()))

    def test_failed_create_uses_only_distinct_receipts_for_cleanup(self) -> None:
        retirement_calls = ["inspect", "rm", "ps", "ps"]
        duplicate_calls = ["create", "start", "create", *retirement_calls]

        for (create_reply, expected_checker_status, expected_calls) in (
            ("no-create-output", 7, ["create"]),
            ("uncertain-create", 7, ["create", *retirement_calls]),
            ("successful-duplicate", 2, duplicate_calls),
            ("interrupted-duplicate", 143, duplicate_calls),
        ):
            with self.subTest(create_reply=create_reply):
                checker_run = self.run_probe(create_reply)

                self.assertEqual(expected_checker_status, checker_run.returncode, msg=checker_run.stderr)
                self.assertEqual(expected_calls, (self.directory / "calls").read_text().splitlines())
                self.assertTrue(all(owned_directory.is_dir() for owned_directory in self.owned_paths()))

                if "rm" in expected_calls:
                    self.assertEqual(["a" * 64], (self.directory / "report.removed").read_text().splitlines())

    def test_unknown_local_retirement_forbids_next_dispatch_and_cleanup(self):
        result = self.run_probe("unknown-retirement")
        self.assertEqual(2, result.returncode, msg=result.stderr)
        self.assertFalse((self.directory / "calls").exists())
        self.assertTrue(all(path.is_dir() for path in self.owned_paths()))

    def test_attachment_deadline_retires_client_and_container_before_releasing_inputs(self):
        result = self.run_probe("attachment-timeout")
        self.assertEqual(124, result.returncode, msg=result.stderr)
        self.assertIn("rm", (self.directory / "calls").read_text().splitlines())
        self.assertTrue(all(not path.exists() for path in self.owned_paths()))

    def test_repeated_signals_do_not_interrupt_teardown(self):
        command, environment = self.invocation("repeated-signals")
        with subprocess.Popen(command, env=environment, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True) as process:
            deadline = time.monotonic() + 10
            while not (self.directory / "ready").exists() and time.monotonic() < deadline:
                time.sleep(0.01)
            self.assertTrue((self.directory / "ready").exists())
            process.send_signal(signal.SIGTERM)
            process.send_signal(signal.SIGHUP)
            _, diagnostic = process.communicate(timeout=10)
        self.assertEqual(0, process.returncode, msg=diagnostic)
        self.assertTrue(all(not path.exists() for path in self.owned_paths()))
