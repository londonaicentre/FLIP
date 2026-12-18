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

picklescan is not the gate on its own. It compares the globals it finds with a denylist, which
misses what the list lacks, and it reads files with its own parser, which does not always read
them the way the unpickler and torch's zip reader do. So every pickle ``torch.load`` or
``pickle.load`` would read is first unpickled here by CPython's own unpickler, which resolves
only the globals ``torch.load(weights_only=True)`` accepts, each to an inert stand-in, and
refuses any other. A file that passes names only globals every FLIP loader already accepts,
so even a loader without ``weights_only`` runs none of its code, and nothing it names runs here.

On success a single JSON object is written to stdout::

    {"issues_count": 0, "infected_files": 0, "scan_err": false, "torchscript": false, "refused": null}

``torchscript`` marks a TorchScript archive. Its pickles name only TorchScript's own classes, so it
scans clean, but loading it runs the program it carries (``code/``, ``constants.pkl``).
``refused`` says why the allowlist load refused the file; picklescan is not run on a refused file.

Any other outcome is a non-zero exit, deliberately with no verdict to parse.
"""

import json
import logging
import os
import pickle
import resource
import struct
import sys
import tarfile
import zipfile
from _compat_pickle import IMPORT_MAPPING, NAME_MAPPING
from typing import IO

# Exit codes. Anything non-zero is a failed scan to the caller; the distinct
# values only make a failure legible in the logs.
EXIT_USAGE = 2
EXIT_SCAN_ERROR = 3

# Spec bound from safetensors (`MAX_HEADER_SIZE`) so a spoofed length never allocates arbitrarily.
_MAX_SAFETENSORS_HEADER_BYTES = 100 * 1024 * 1024
_STRICT_PICKLE_SUFFIXES = (".pt", ".pth", ".pkl", ".pickle")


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


# What `torch._weights_only_unpickler._get_allowed_globals()` returns in torch 2.13, the globals
# `torch.load(weights_only=True)` resolves without `add_safe_globals` (which no FLIP loader calls).
# Regenerate: python -c "from torch._weights_only_unpickler import _get_allowed_globals as g; print(*sorted(g()))"
_ALLOWED_GLOBALS = frozenset(
    """
    _codecs.encode builtins.bytearray builtins.complex builtins.set collections.Counter collections.OrderedDict
    torch.BFloat16Storage torch.BFloat16Tensor torch.BoolStorage torch.BoolTensor torch.ByteStorage torch.ByteTensor
    torch.CharStorage torch.CharTensor torch.ComplexDoubleStorage torch.ComplexFloatStorage torch.DoubleStorage
    torch.DoubleTensor torch.FloatStorage torch.FloatTensor torch.HalfStorage torch.HalfTensor torch.IntStorage
    torch.IntTensor torch.LongStorage torch.LongTensor torch.QInt32Storage torch.QInt8Storage torch.QUInt2x4Storage
    torch.QUInt4x2Storage torch.QUInt8Storage torch.ShortStorage torch.ShortTensor torch.Size torch.Tensor
    torch._tensor._rebuild_from_type_v2 torch._utils._rebuild_device_tensor_from_cpu_tensor
    torch._utils._rebuild_device_tensor_from_numpy torch._utils._rebuild_meta_tensor_no_storage
    torch._utils._rebuild_nested_tensor torch._utils._rebuild_parameter torch._utils._rebuild_parameter_with_state
    torch._utils._rebuild_qtensor torch._utils._rebuild_sparse_tensor torch._utils._rebuild_tensor
    torch._utils._rebuild_tensor_v2 torch._utils._rebuild_tensor_v3 torch._utils._rebuild_wrapper_subclass
    torch.bfloat16 torch.bits16 torch.bits1x8 torch.bits2x4 torch.bits4x2 torch.bits8 torch.bool torch.complex128
    torch.complex32 torch.complex64 torch.cuda.BFloat16Storage torch.cuda.BFloat16Tensor torch.cuda.BoolStorage
    torch.cuda.BoolTensor torch.cuda.ByteStorage torch.cuda.ByteTensor torch.cuda.CharStorage torch.cuda.CharTensor
    torch.cuda.ComplexDoubleStorage torch.cuda.ComplexFloatStorage torch.cuda.DoubleStorage torch.cuda.DoubleTensor
    torch.cuda.FloatStorage torch.cuda.FloatTensor torch.cuda.HalfStorage torch.cuda.HalfTensor torch.cuda.IntStorage
    torch.cuda.IntTensor torch.cuda.LongStorage torch.cuda.LongTensor torch.cuda.ShortStorage torch.cuda.ShortTensor
    torch.cuda.sparse.BFloat16Tensor torch.cuda.sparse.ByteTensor torch.cuda.sparse.CharTensor
    torch.cuda.sparse.DoubleTensor torch.cuda.sparse.FloatTensor torch.cuda.sparse.HalfTensor
    torch.cuda.sparse.IntTensor torch.cuda.sparse.LongTensor torch.cuda.sparse.ShortTensor torch.device
    torch.float16 torch.float32 torch.float4_e2m1fn_x2 torch.float64 torch.float8_e4m3fn torch.float8_e4m3fnuz
    torch.float8_e5m2 torch.float8_e5m2fnuz torch.float8_e8m0fnu torch.int1 torch.int16 torch.int2 torch.int3
    torch.int32 torch.int4 torch.int5 torch.int6 torch.int64 torch.int7 torch.int8 torch.nn.parameter.Parameter
    torch.per_channel_affine torch.per_channel_affine_float_qparams torch.per_channel_symmetric
    torch.per_tensor_affine torch.per_tensor_symmetric torch.qint32 torch.qint8 torch.quint2x4 torch.quint4x2
    torch.quint8 torch.serialization._get_layout torch.sparse.BFloat16Tensor torch.sparse.ByteTensor
    torch.sparse.CharTensor torch.sparse.DoubleTensor torch.sparse.FloatTensor torch.sparse.HalfTensor
    torch.sparse.IntTensor torch.sparse.LongTensor torch.sparse.ShortTensor torch.storage.TypedStorage
    torch.storage.UntypedStorage torch.uint1 torch.uint16 torch.uint2 torch.uint3 torch.uint32 torch.uint4
    torch.uint5 torch.uint6 torch.uint64 torch.uint7 torch.uint8
    """.split()
)

# torch.load reads a file as a zip only when it starts with this; anything else it unpickles from byte 0.
_ZIP_LOCAL_HEADER = b"PK\x03\x04"
# The first pickle of torch's pre-zip format; four more follow it (protocol, sys info, the object, storage keys).
_TORCH_LEGACY_MAGIC = 0x1950A86A20F9469CFC6C
_TORCH_LEGACY_PICKLES_AFTER_MAGIC = 4


class _Refused(Exception):
    """The file names a global outside the allowlist, or is built to be read two ways."""


class _Inert:
    """What every allowed global, and every tensor storage, unpickles to here: nothing runs.

    Calling it, building it, or filling it with items accepts anything and does nothing, so the
    unpickler walks the whole stream without any code from it running.
    """

    def __new__(cls, *args: object, **kwargs: object) -> "_Inert":
        return object.__new__(cls)

    def __init__(self, *args: object, **kwargs: object) -> None:
        pass

    def __call__(self, *args: object, **kwargs: object) -> "_Inert":
        return _Inert()

    def __setstate__(self, state: object) -> None:
        pass

    def __setitem__(self, key: object, value: object) -> None:
        pass

    def append(self, item: object) -> None:
        pass

    def extend(self, items: object) -> None:
        pass

    def add(self, item: object) -> None:
        pass


class _AllowlistUnpickler(pickle.Unpickler):
    """CPython's unpickler, resolving only the allowed globals, each to ``_Inert``."""

    def find_class(self, module: str, name: str) -> type:
        """Refuse a global outside the allowlist; stand an inert class in for one inside it.

        Args:
            module (str): The module the pickle names.
            name (str): The name it asks for in that module.

        Returns:
            type: ``_Inert``.

        Raises:
            _Refused: When the global is not on the allowlist.
        """
        # The renames the default find_class applies to protocol 0-2 pickles (``__builtin__`` and the like).
        if (module, name) in NAME_MAPPING:
            module, name = NAME_MAPPING[(module, name)]
        elif module in IMPORT_MAPPING:
            module = IMPORT_MAPPING[module]
        if f"{module}.{name}" not in _ALLOWED_GLOBALS:
            raise _Refused(f"names {module}.{name}, which weights_only loading refuses")
        return _Inert

    def persistent_load(self, pid: object) -> _Inert:
        """Stand in for a tensor storage without reading it.

        Args:
            pid (object): The persistent id; its globals were already checked as it was unpickled.

        Returns:
            _Inert: The stand-in.
        """
        return _Inert()


def _load_one(stream: IO[bytes]) -> object:
    """Unpickle one pickle from the stream through the allowlist.

    Args:
        stream (IO[bytes]): Positioned at the pickle; left just after its STOP.

    Returns:
        object: What it unpickled to, made of plain containers and ``_Inert``.
    """
    # latin1 decodes any protocol 0-2 string, so no stream fails on its text encoding alone.
    return _AllowlistUnpickler(stream, encoding="latin1").load()


def _refusal(path: str) -> str | None:
    """Unpickle every pickle a loader would read from the file, through the allowlist.

    The pickles are found the way ``torch.load`` finds them: a file that starts with a zip
    header is a zip whose ``.pkl`` members it reads, anything else it unpickles from byte 0
    (once, or five times for its pre-zip format). A plain ``pickle.load`` reads the first of those.

    Args:
        path (str): The file.

    Returns:
        str | None: Why the file is refused, or None when every pickle loads.

    Raises:
        Exception: Whatever the unpickler raises on a stream it cannot read, so the scan fails closed.
    """
    try:
        with open(path, "rb") as f:
            if f.read(len(_ZIP_LOCAL_HEADER)) == _ZIP_LOCAL_HEADER:
                _load_zip_members(path)
                return None
        if zipfile.is_zipfile(path):
            raise _Refused("is a zip archive behind other content: torch unpickles it from byte 0, zip readers do not")
        if tarfile.is_tarfile(path):
            raise _Refused("is a tar archive, torch's oldest format, which weights_only loading refuses")
        with open(path, "rb") as f:
            first = _load_one(f)
            if type(first) is int and first == _TORCH_LEGACY_MAGIC:
                for _ in range(_TORCH_LEGACY_PICKLES_AFTER_MAGIC):
                    _load_one(f)
    except _Refused as refused:
        return str(refused)
    return None


def _load_zip_members(path: str) -> None:
    """Unpickle every ``.pkl`` member of a zip, after refusing one that holds a name twice.

    torch's reader matches member names regardless of case, and given two of a name it reads
    a different one than Python's ``zipfile`` does, so names are compared case-folded and a
    repeated one is refused outright: ``torch.save`` never writes one.

    Args:
        path (str): The zip.

    Raises:
        _Refused: On a repeated member name or a member naming a refused global.
    """
    with zipfile.ZipFile(path) as archive:
        members = archive.infolist()
        seen: set[str] = set()
        for member in members:
            name = member.filename.casefold()
            if name in seen:
                raise _Refused(f"holds two members named {member.filename!r}")
            seen.add(name)
        for member in members:
            if member.filename.casefold().endswith(".pkl"):
                with archive.open(member) as stream:
                    _load_one(stream)


def _safetensors_refusal(path: str) -> str | None:
    """Verify a ``.safetensors`` upload's container format and header layout.

    Rejects disguised zip/tar archives (including polyglots with trailing EOCD),
    invalid or out-of-bounds header lengths, non-JSON/non-object headers, and
    invalid tensor ``data_offsets``.
    """
    if zipfile.is_zipfile(path):
        return "zip archive disguised as safetensors"
    if tarfile.is_tarfile(path):
        return "tar archive disguised as safetensors"
    try:
        with open(path, "rb") as fh:
            file_size = os.fstat(fh.fileno()).st_size
            if file_size < 8:
                return "invalid safetensors: truncated header length"
            header_len = struct.unpack("<Q", fh.read(8))[0]
            if header_len == 0:
                return "invalid safetensors: empty header"
            if header_len > _MAX_SAFETENSORS_HEADER_BYTES:
                return "invalid safetensors: header exceeds size limit"
            if 8 + header_len > file_size:
                return "invalid safetensors: header length runs past EOF"
            header_bytes = fh.read(header_len)
    except OSError as exc:
        return f"invalid safetensors: {type(exc).__name__}"

    if not header_bytes.startswith(b"{"):
        return "invalid safetensors: header does not start with a JSON object"
    try:
        header = json.loads(header_bytes.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        return f"invalid safetensors: non-JSON header ({type(exc).__name__})"
    if not isinstance(header, dict):
        return "invalid safetensors: header must be a JSON object"

    data_len = file_size - 8 - header_len
    for key, value in header.items():
        if key == "__metadata__":
            if not isinstance(value, dict) or not all(
                isinstance(k, str) and isinstance(v, str) for k, v in value.items()
            ):
                return "invalid safetensors: __metadata__ must map strings to strings"
            continue
        if not isinstance(value, dict):
            return f"invalid safetensors: tensor entry {key!r} is not an object"
        dtype = value.get("dtype")
        shape = value.get("shape")
        offsets = value.get("data_offsets")
        if not isinstance(dtype, str) or not dtype:
            return f"invalid safetensors: tensor {key!r} has missing dtype"
        if not isinstance(shape, list) or not all(type(dim) is int and dim >= 0 for dim in shape):
            return f"invalid safetensors: tensor {key!r} has invalid shape"
        if (
            not isinstance(offsets, list)
            or len(offsets) != 2
            or not all(type(pos) is int for pos in offsets)
            or not (0 <= offsets[0] <= offsets[1] <= data_len)
        ):
            return f"invalid safetensors: tensor {key!r} has out-of-range data_offsets"
    return None


def _looks_like_pickle_or_archive(path: str) -> bool:
    """Return whether ``path`` opens as a known archive container or binary pickle/numpy header."""
    if zipfile.is_zipfile(path) or tarfile.is_tarfile(path):
        return True
    try:
        with open(path, "rb") as fh:
            head = fh.read(16)
    except OSError:
        return False
    return head.startswith((b"PK\x03\x04", b"PK\x05\x06", b"7z\xbc\xaf'\x1c", b"\x93NUMPY")) or (
        len(head) >= 2 and head[0] == 0x80 and 2 <= head[1] <= 5
    )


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

    unreadable: Exception | None = None
    lower_path = path.lower()
    is_safetensors = lower_path.endswith(".safetensors")
    strict_pickle = lower_path.endswith(_STRICT_PICKLE_SUFFIXES)
    looks_like_binary_pickle = False
    try:
        torchscript = _is_torchscript(path)
        refused = None
        result = None
        if not torchscript:
            if is_safetensors:
                refused = _safetensors_refusal(path)
            else:
                looks_like_binary_pickle = False if strict_pickle else _looks_like_pickle_or_archive(path)
                try:
                    refused = _refusal(path)
                except Exception as e:
                    # Still scanned: a stream that names a dangerous global before it breaks is malicious, not broken.
                    unreadable = e
                should_scan = refused is None and (strict_pickle or looks_like_binary_pickle or unreadable is None)
                result = scan_file_path(path) if should_scan else None
    except Exception as e:
        # Deliberately broad, and deliberately not re-raised: a traceback on
        # stderr says nothing the parent can use, and under a hit address-space
        # limit even formatting one can fail. The exit code is the signal.
        print(f"picklescan failed: {type(e).__name__}", file=sys.stderr)
        return EXIT_SCAN_ERROR
    if (
        unreadable is not None
        and (strict_pickle or looks_like_binary_pickle)
        and not (result and (result.issues_count or result.infected_files))
    ):
        print(f"the unpickler could not read it: {type(unreadable).__name__}", file=sys.stderr)
        return EXIT_SCAN_ERROR
    if exhaustion.hit:
        # The scan came back with counters that mean "clean" only because the
        # parse it could not finish was swallowed. No verdict to parse.
        print("picklescan ran out of memory while parsing", file=sys.stderr)
        return EXIT_SCAN_ERROR
    json.dump(
        {
            "issues_count": int(result.issues_count) if result else 0,
            "infected_files": int(result.infected_files) if result else 0,
            "scan_err": bool(result.scan_err) if result else False,
            "torchscript": torchscript,
            "refused": refused,
        },
        sys.stdout,
    )
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
