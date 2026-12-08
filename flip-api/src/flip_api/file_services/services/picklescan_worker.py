# Copyright (c) Guy's and St Thomas' NHS Foundation Trust & King's College London
# Licensed under the Apache License, Version 2.0 (the "License");
# you may not use this file except in compliance with the License.
# You may obtain a copy of the License at
#     http://www.apache.org/licenses/LICENSE-2.0
# Unless required by applicable law or agreed to in writing, software
# distributed under the License is distributed on an "AS IS" BASIS,
# WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied.
# See the License for the specific language governing permissions and
# limitations under the License.
#

"""Out-of-process picklescan worker for the model-file scan pipeline (#1743).

``malware_scan_service`` runs this script with the *same interpreter* that
runs the API (``sys.executable``, hence the same venv and the same
``picklescan`` install) and by absolute file path, so the script never needs
``flip_api`` on the import path and imports nothing from it. Keeping it
import-free of the application also keeps the child small: the only thing it
loads under the resource limits below is ``picklescan`` itself.

Usage::

    python picklescan_worker.py <file> <address_space_bytes> <cpu_seconds>

The limits are applied with ``setrlimit`` *before* picklescan is imported, so
every allocation the scan makes — including the ones picklescan makes while
walking a hostile archive — is charged against them. Exceeding the address
space raises ``MemoryError`` in the child and exceeding the CPU budget kills
it with ``SIGXCPU``; either way the parent sees a non-zero exit and no
parseable verdict, which it treats as a failed scan (fail-closed). The API
process itself is never the one that grows.

Exhaustion needs care: picklescan walks a pickle inside ``except Exception``
(``scanner.py::_list_globals``), so a ``MemoryError`` is swallowed there and
the file comes back as *not a pickle at all* — ``ScanResult([], scan_err=False)``,
which is a CLEAN verdict. So this worker watches picklescan's own log for the
error it swallows (``_SwallowedMemoryError``) and fails the scan when it sees
one. Watching the exception picklescan actually caught is what makes this
exact; an earlier version walked the pickle streams itself first, and that
only stood in for the scan while both happened to need the same memory — a
``BINBYTES`` argument is one exact-size allocation, so a file sized into the
few MiB between the two came back CLEAN. The walk was also wrong twice in
the other direction: it walked a legacy ``.pt`` to EOF, past the last pickle
into the raw tensor bytes (a random length there is exhaustion, so a good
checkpoint would have failed), and it only looked at members selected by
suffix, while picklescan also scans members selected by pickle magic and
``.npy`` members with an object dtype.

On success a single JSON object is written to stdout::

    {"issues_count": 0, "infected_files": 0, "scan_err": false, "torchscript": false}

``torchscript`` marks a TorchScript archive. Its pickles name only TorchScript's own classes, so it
scans clean, but loading it runs the program it carries (``code/``, ``constants.pkl``).

Any other outcome is a non-zero exit, deliberately with no verdict to parse.
"""

import json
import logging
import resource
import sys
import zipfile

# Exit codes. Anything non-zero is a failed scan to the caller; the distinct
# values only make a failure legible in the logs.
EXIT_USAGE = 2
EXIT_SCAN_ERROR = 3


def _apply_limits(address_space_bytes: int, cpu_seconds: int) -> None:
    """Cap the child's address space and CPU time.

    Args:
        address_space_bytes (int): Hard cap on the virtual address space
            (``RLIMIT_AS``). Allocations beyond it raise ``MemoryError``.
        cpu_seconds (int): Hard cap on consumed CPU time (``RLIMIT_CPU``).
            The kernel sends ``SIGXCPU`` at it. It cannot fire before the
            parent's wall-clock timeout — CPU time never exceeds wall time in
            a single-threaded child — so its job is the child the parent has
            stopped waiting for: one orphaned when the API dies mid-scan would
            otherwise spin until the container is reaped.
    """
    resource.setrlimit(resource.RLIMIT_AS, (address_space_bytes, address_space_bytes))
    resource.setrlimit(resource.RLIMIT_CPU, (cpu_seconds, cpu_seconds))


def _claim_the_oom_kill() -> None:
    """Ask the kernel to pick this process first if the cgroup runs out.

    The child shares the hub task's memory, so its own address-space cap is
    not the only limit in play: when the task reaches its share the cgroup's
    OOM killer chooses a victim. Raising our own ``oom_score_adj`` needs no
    privilege and makes the scan that victim, rather than the API beside it.
    Best-effort — the file does not exist off Linux.
    """
    try:
        with open("/proc/self/oom_score_adj", "w", encoding="ascii") as fh:
            fh.write("1000")
    except OSError:
        pass


class _SwallowedMemoryError(logging.Handler):
    """Notice the exhaustion picklescan catches and reports as a clean file.

    ``_list_globals`` wraps its opcode walk in ``except Exception`` and logs
    the error with ``exc_info`` at DEBUG before swallowing it; with no GLOBAL
    collected before that point, ``scan_pickle_bytes`` turns it into
    ``ScanResult([], scan_err=False)``. A record whose exception is a
    ``MemoryError`` is therefore the one case where the scan did not finish
    and cannot say so itself, and the caller is told to fail closed instead.

    Only ``MemoryError``: picklescan also logs swallowed parse errors for
    tensor storages whose first bytes look like pickle magic, and failing on
    those would reject real checkpoints.
    """

    def __init__(self) -> None:
        super().__init__()
        self.hit = False

    def emit(self, record: logging.LogRecord) -> None:
        """Flag a record carrying an exhausted ``MemoryError``.

        Args:
            record (logging.LogRecord): The record picklescan logged.
        """
        exception = record.exc_info[0] if record.exc_info else None
        if exception is not None and issubclass(exception, MemoryError):
            self.hit = True


def _watch_for_swallowed_exhaustion() -> _SwallowedMemoryError:
    """Attach the handler to picklescan's logger and unmute it.

    The level has to be DEBUG: ``_log.debug(..., exc_info=True)`` builds the
    record only when the logger is enabled for it, so a handler alone would
    see nothing.

    Returns:
        _SwallowedMemoryError: The handler to ask after the scan.
    """
    handler = _SwallowedMemoryError()
    scan_log = logging.getLogger("picklescan")
    scan_log.setLevel(logging.DEBUG)
    scan_log.addHandler(handler)
    return handler


def _is_torchscript(path: str) -> bool:
    """Tell whether a file is TorchScript, which ``torch.jit.load`` runs whatever its name.

    Two forms load: a zip with a ``code/`` folder or ``constants.pkl``, and a flatbuffer, whose bytes 4-8
    are ``PTMF`` (``torch.jit.save_jit_module_to_flatbuffer``).

    Args:
        path (str): The file to look at.

    Returns:
        bool: True for TorchScript in either form; False for anything else.

    Raises:
        zipfile.BadZipFile: For a file that looks like a zip but will not open, so the scan fails closed.
    """
    with open(path, "rb") as f:
        if f.read(8)[4:8] == b"PTMF":
            return True
    if not zipfile.is_zipfile(path):
        return False
    with zipfile.ZipFile(path) as archive:
        names = archive.namelist()
    return any(name.split("/")[1:2] == ["code"] or name.rsplit("/", 1)[-1] == "constants.pkl" for name in names)


def main(argv: list[str]) -> int:
    """Scan one file and print its raw picklescan counters as JSON.

    The verdict mapping stays in the parent: this script reports only what
    picklescan found, so that the policy (dangerous outranks a scan error,
    an inconclusive scan fails closed) lives in one place.

    Args:
        argv (list[str]): ``[script, file, address_space_bytes, cpu_seconds]``.

    Returns:
        int: 0 when the scan completed and a verdict was printed, non-zero
        otherwise.
    """
    if len(argv) != 4:
        print("usage: picklescan_worker.py <file> <address_space_bytes> <cpu_seconds>", file=sys.stderr)
        return EXIT_USAGE
    path = argv[1]
    try:
        address_space_bytes = int(argv[2])
        cpu_seconds = int(argv[3])
    except ValueError:
        print("limits must be integers", file=sys.stderr)
        return EXIT_USAGE

    _apply_limits(address_space_bytes, cpu_seconds)
    _claim_the_oom_kill()

    # Imported after the limits are in place, and inside main() so that
    # importing this module (e.g. for its exit codes) never pulls picklescan in.
    from picklescan.scanner import scan_file_path

    exhaustion = _watch_for_swallowed_exhaustion()

    try:
        result = scan_file_path(path)
        torchscript = _is_torchscript(path)
    except Exception as e:
        # Deliberately broad, and deliberately not re-raised: a traceback on
        # stderr says nothing the parent can use, and under a hit address-space
        # limit even formatting one can fail. The exit code is the signal.
        print(f"picklescan failed: {type(e).__name__}", file=sys.stderr)
        return EXIT_SCAN_ERROR
    if exhaustion.hit:
        # The scan came back with counters that mean "clean" only because the
        # parse it could not finish was swallowed. No verdict to parse.
        print("picklescan ran out of memory while parsing", file=sys.stderr)
        return EXIT_SCAN_ERROR
    json.dump(
        {
            "issues_count": int(result.issues_count),
            "infected_files": int(result.infected_files),
            "scan_err": bool(result.scan_err),
            "torchscript": torchscript,
        },
        sys.stdout,
    )
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
