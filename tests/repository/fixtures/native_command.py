#!/usr/bin/env python3
"""Inject a single native receipt, drain or cleanup fault through PATH."""

from tools.container_guard import require_container

require_container()

import json
import os
import pathlib
import signal
import subprocess
import sys
import time


def _replace_receipt(node_type: str, *, pending_receipt: pathlib.Path, receipt: pathlib.Path) -> None:
    match node_type:
        case "fifo":
            os.mkfifo(receipt)
        case "directory":
            receipt.mkdir()
        case "symlink":
            receipt.symlink_to(pending_receipt)
        case _:
            raise ValueError(f"Unknown receipt {node_type=}")

    raise SystemExit(0)


def _mutate_completion(*, pending_receipt: pathlib.Path, receipt: pathlib.Path) -> None:
    status_fault = os.environ["NATIVE_STATUS_MUTATION"]

    invalid_statuses = {
        "nul": b"0\0\n",
        "cr": b"0\r\n",
        "missing-lf": b"0",
        "extra-lf": (b"0\n"
                     b"\n"),
        "extra-line": (b"0\n"
                       b"7\n"),
        "negative": b"-1\n",
        "256": b"256\n",
        "text": b"unknown\n",
    }

    if status_fault in invalid_statuses:
        pending_receipt.write_bytes(invalid_statuses[status_fault])
    elif status_fault.startswith("deadline-"):
        _replace_receipt(
            status_fault.removeprefix("deadline-"),
            pending_receipt=pending_receipt,
            receipt=receipt.with_name("status.deadline"),
        )
    elif status_fault in {"directory", "fifo", "symlink"}:
        _replace_receipt(status_fault, pending_receipt=pending_receipt, receipt=receipt)


def _publish(*, pending_receipt: pathlib.Path, receipt: pathlib.Path) -> None:
    failed_phase = os.environ["NATIVE_PUBLICATION_FAILURE"]
    ready_receipt = pending_receipt if receipt.name == "status.ready" else receipt.with_name("status.ready")

    # Direct utility probes have no live anchor.
    if ready_receipt.is_file():
        anchor_pid = int(ready_receipt.read_text())
    else:
        anchor_pid = 0

    control_file = pathlib.Path(os.environ["NATIVE_CONTROL"])
    staged_control = control_file.with_name(control_file.name + ".pending")

    staged_control.write_text(json.dumps({"anchor": anchor_pid, "directory": str(receipt.parent)}))
    staged_control.replace(control_file)

    if (receipt.name == "status.ready") and (os.environ.get("NATIVE_CORRUPT_READY") == "1"):
        pending_receipt.write_bytes(b"not-the-anchor\n")

    if (receipt.name == "status.release") and failed_phase.startswith("release-"):
        _replace_receipt(
            failed_phase.removeprefix("release-"),
            pending_receipt=pending_receipt,
            receipt=receipt,
        )

    if receipt.name.removeprefix("status.") == failed_phase:
        if os.environ.get("NATIVE_CANCEL_PUBLICATION") == "1":
            owner_pid = int(pathlib.Path("/proc", str(anchor_pid), "stat").read_text().split()[3])

            os.kill(owner_pid, signal.SIGTERM)

        if "NATIVE_PUBLICATION_FAILED_AT" in os.environ:
            pathlib.Path(os.environ["NATIVE_PUBLICATION_FAILED_AT"]).write_text(str(time.monotonic()))

        raise SystemExit(29)

    if receipt.name == "status":
        _mutate_completion(pending_receipt=pending_receipt, receipt=receipt)


def _cleanup(removal_arguments: list[str]) -> None:
    cleanup_fault = os.environ.get("NATIVE_CLEANUP_FAILURE")

    if cleanup_fault == "after-delete":
        subprocess.run(["/bin/rm", *removal_arguments], check=True)

    if cleanup_fault in {"1", "after-delete"}:
        if "NATIVE_CANCEL_CLEANUP" in os.environ:
            os.kill(os.getppid(), int(os.environ["NATIVE_CANCEL_CLEANUP"]))

        if cleanup_fault == "after-delete":
            sys.stderr.write("fixture cleanup failed after deletion\n")

        raise SystemExit(23)


if __name__ == "__main__":
    utility = pathlib.Path(sys.argv[0]).name
    utility_arguments = sys.argv[1:]

    match utility:
        case "mv":
            _publish(pending_receipt=pathlib.Path(utility_arguments[-2]), receipt=pathlib.Path(utility_arguments[-1]))
        case "head":
            if utility_arguments[-1].endswith("/status") and (os.environ["NATIVE_STATUS_MUTATION"] == "read-error"):
                raise SystemExit(31)

            if (utility_arguments == ["-c", "8388608"]) and (os.environ.get("NATIVE_DRAIN_FAILURE") == "1"):
                raise SystemExit(33)
        case "rm":
            _cleanup(utility_arguments)
        case _:
            raise SystemExit("Use a named test utility symlink: mv, head or rm.")

    os.execv("/bin/" + utility, [utility, *utility_arguments])
