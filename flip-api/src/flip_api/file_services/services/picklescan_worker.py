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
which is a CLEAN verdict. So this worker first walks the same streams itself
(``_verify_pickle_streams``), building the same opcode list so the walk needs
the same memory: exhaustion that would have been hidden is raised here and
reported as a failed scan instead.

On success a single JSON object is written to stdout::

    {"issues_count": 0, "infected_files": 0, "scan_err": false}

Any other outcome is a non-zero exit, deliberately with no verdict to parse.
"""

import json
import pickletools
import resource
import sys
import zipfile

# Exit codes. Anything non-zero is a failed scan to the caller; the distinct
# values only make a failure legible in the logs.
EXIT_USAGE = 2
EXIT_SCAN_ERROR = 3

# The member names picklescan treats as pickle streams inside a zip container,
# copied from its own ``_pickle_file_extensions`` (``scanner.py``): the
# verification below has to walk exactly the streams the scan will.
_PICKLE_MEMBER_SUFFIXES = (".pkl", ".pickle", ".joblib", ".dat", ".data")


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


def _walk_streams(stream) -> None:
    """Read every pickle in a stream into opcode tuples, as picklescan does.

    One tuple per opcode, collected into a list, because picklescan collects
    them into a list: the walk has to need the same memory as the scan it
    stands in for, or it would pass where the scan blows up. ``genops`` stops
    at ``STOP``, so the position is read back to continue with the next pickle
    in the stream, which is how picklescan finds more than one.

    Args:
        stream (IO[bytes]): Binary stream to walk.
    """
    while True:
        list(pickletools.genops(stream))
        position = stream.tell()
        if stream.read(1) == b"":
            return
        stream.seek(position)


def _verify_pickle_streams(path: str) -> str | None:
    """Walk every pickle stream picklescan will visit; report exhaustion.

    A ``MemoryError`` under the address-space cap is what this exists to
    catch: picklescan swallows it and reports the file as not-a-pickle, i.e.
    clean. Here it is a failed scan. Only exhaustion is reported — any other
    parse error is left to picklescan, whose verdict for those bytes (a
    partial parse is ``scan_err``, already fail-closed in the parent) counts.

    Args:
        path (str): Absolute path of the file to walk.

    Returns:
        str | None: Why the walk could not complete under the limits, or None
        when every stream parsed.
    """
    try:
        if zipfile.is_zipfile(path):
            with zipfile.ZipFile(path) as archive:
                for member in archive.namelist():
                    if member.lower().endswith(_PICKLE_MEMBER_SUFFIXES):
                        with archive.open(member) as stream:
                            _walk_streams(stream)
            return None
        with open(path, "rb") as stream:
            _walk_streams(stream)
    except (MemoryError, RecursionError) as e:
        return f"the pickle walk ran out of memory ({type(e).__name__})"
    except Exception:
        # Not a pickle stream (or not a readable container): picklescan's own
        # verdict for these bytes stands.
        return None
    return None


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

    exhausted = _verify_pickle_streams(path)
    if exhausted is not None:
        print(f"picklescan would not complete: {exhausted}", file=sys.stderr)
        return EXIT_SCAN_ERROR

    # Imported after the limits are in place, and inside main() so that
    # importing this module (e.g. for its exit codes) never pulls picklescan in.
    from picklescan.scanner import scan_file_path

    try:
        result = scan_file_path(path)
    except Exception as e:
        # Deliberately broad, and deliberately not re-raised: a traceback on
        # stderr says nothing the parent can use, and under a hit address-space
        # limit even formatting one can fail. The exit code is the signal.
        print(f"picklescan failed: {type(e).__name__}", file=sys.stderr)
        return EXIT_SCAN_ERROR
    json.dump(
        {
            "issues_count": int(result.issues_count),
            "infected_files": int(result.infected_files),
            "scan_err": bool(result.scan_err),
        },
        sys.stdout,
    )
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
