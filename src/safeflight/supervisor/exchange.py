"""Bounded read-only current.json consumer for tfg.safeflight-exchange/1.

Reference: TFG safeflight-mission-v1.md section 8. The digest detects corruption,
not the writer's identity. This module never opens a vehicle or sends commands.
"""

import hashlib
import json
import os
import stat
from dataclasses import dataclass
from pathlib import Path

from safeflight.i18n import t
from safeflight.supervisor.mission import validate_mission

SCHEMA = "tfg.safeflight-exchange/1"
MAX_BYTES = 4 * 1024 * 1024
KEYS = {"schema", "content_sha256", "content", "live_telemetry", "authority"}


class ExchangeRejected(ValueError):
    pass


def open_snapshot_descriptor(path):
    """Read-only handle that allows the publisher's atomic replace on Windows.

    FILE_SHARE_DELETE shares rename/delete operations; it grants no write/delete
    access to this reader and changes no ACL. Reparse points remain rejected.
    See Microsoft's CreateFileW / GetFileInformationByHandleEx documentation.
    """
    if os.name != "nt":
        return os.open(
            path, os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0)
        )
    import ctypes
    import msvcrt
    from ctypes import wintypes

    kernel = ctypes.WinDLL("kernel32", use_last_error=True)
    create = kernel.CreateFileW
    create.argtypes = [
        wintypes.LPCWSTR,
        wintypes.DWORD,
        wintypes.DWORD,
        ctypes.c_void_p,
        wintypes.DWORD,
        wintypes.DWORD,
        wintypes.HANDLE,
    ]
    create.restype = wintypes.HANDLE
    close = kernel.CloseHandle
    close.argtypes = [wintypes.HANDLE]
    close.restype = wintypes.BOOL
    handle = create(str(path), 0x80000000, 0x1 | 0x2 | 0x4, None, 3, 0x00200000 | 0x08000000, None)
    if handle == ctypes.c_void_p(-1).value:
        raise ctypes.WinError(ctypes.get_last_error())
    try:

        class Attributes(ctypes.Structure):
            _fields_ = [("attributes", wintypes.DWORD), ("reparse_tag", wintypes.DWORD)]

        query = kernel.GetFileInformationByHandleEx
        query.argtypes = [wintypes.HANDLE, ctypes.c_int, ctypes.c_void_p, wintypes.DWORD]
        query.restype = wintypes.BOOL
        info = Attributes()
        if not query(handle, 9, ctypes.byref(info), ctypes.sizeof(info)):
            raise ctypes.WinError(ctypes.get_last_error())
        if info.attributes & 0x400:
            raise ExchangeRejected("CURRENT_LINK_OR_REPARSE_POINT")
        fd = msvcrt.open_osfhandle(handle, os.O_RDONLY | os.O_BINARY | os.O_NOINHERIT)
    except BaseException:
        close(handle)
        raise
    return fd  # fdopen owns and closes both descriptor and native handle


def parse_exchange(data, *, now=None):
    if len(data) > MAX_BYTES:
        raise ExchangeRejected("FILE_TOO_LARGE")

    def unique(pairs):
        result = {}
        for key, value in pairs:
            if key in result:
                raise ExchangeRejected("JSON_FIELD_REPEATED: " + key)
            result[key] = value
        return result

    def constant(_):
        raise ValueError("non-finite JSON")

    try:
        document = json.loads(
            data.decode("utf-8"), object_pairs_hook=unique, parse_constant=constant
        )
    except ExchangeRejected:
        raise
    except UnicodeDecodeError, ValueError, RecursionError:
        raise ExchangeRejected("NOT_COMPLETE_JSON") from None
    if not isinstance(document, dict):
        raise ExchangeRejected("NOT_A_DOCUMENT")
    ex = document.get("exchange")
    if not isinstance(ex, dict) or ex.get("schema") != SCHEMA:
        raise ExchangeRejected("EXCHANGE_SCHEMA_NOT_SUPPORTED")
    if set(ex) != KEYS:
        raise ExchangeRejected("EXCHANGE_FIELDS")
    if ex["live_telemetry"] is not False or ex["authority"] != "NONE":
        raise ExchangeRejected("EXCHANGE_CLAIMS_LIVE_DATA_OR_AUTHORITY")
    try:
        canonical = json.dumps(
            {k: v for k, v in document.items() if k != "exchange"},
            sort_keys=True,
            separators=(",", ":"),
            ensure_ascii=False,
            allow_nan=False,
        ).encode("utf-8")
    except ValueError, UnicodeError, RecursionError:
        raise ExchangeRejected("NOT_COMPLETE_JSON") from None
    if hashlib.sha256(canonical).hexdigest() != ex["content_sha256"]:
        raise ExchangeRejected("CONTENT_HASH_MISMATCH")
    try:
        validate_mission(document, now)
    except ValueError as exc:
        raise ExchangeRejected("SNAPSHOT_REJECTED: " + str(exc)) from None
    verification = document["mission"]["run_verification"]
    expected = (
        "PLANNING_STATE"
        if verification is None
        else "HISTORICAL_RECORD"
        if verification["status"] == "VERIFIED"
        else "HISTORICAL_RECORD_NOT_VERIFIED"
    )
    if ex["content"] != expected:
        raise ExchangeRejected("CONTENT_LABEL")
    return document


@dataclass(frozen=True)
class ExchangeRead:
    document: dict | None
    sha256: str
    access_note: str


class ExchangeReader:
    """One open/read/close per poll. Unchanged bytes are not a new snapshot.

    Call in an I/O worker. The GUI then passes a new document to the existing
    adapter, whose monotonic timestamp and identity checks remain authoritative.
    Only current.json is opened; no directory scan, temporaries or sidecar paths.
    """

    def __init__(self, directory, *, filename="current.json", document_parser=parse_exchange):
        if not directory or not Path(directory).is_absolute():
            raise ExchangeRejected("EXCHANGE_DIR_EXPLICIT_ABSOLUTE_REQUIRED")
        self.directory = Path(directory)
        if filename not in ("current.json", "observation.json"):
            raise ExchangeRejected("EXCHANGE_FILENAME_NOT_SUPPORTED")
        self.filename, self.document_parser = filename, document_parser
        self.last_digest = None

    def read(self):
        ds = self.directory.stat()
        if not stat.S_ISDIR(ds.st_mode):
            raise ExchangeRejected("EXCHANGE_DIR_MISSING")
        windows_access = os.name == "nt"
        if not windows_access and ds.st_mode & 0o022:
            raise ExchangeRejected("EXCHANGE_DIR_WRITABLE_BY_OTHER_ACCOUNTS")
        note = (
            t("ACL de Windows: revisar quién puede sustituir current.json")
            if windows_access
            else t(
                "Directorio POSIX sin escritura de grupo/otros; identidad del escritor no autenticada"
            )
        )
        path = self.directory / self.filename
        metadata = path.lstat()
        if stat.S_ISLNK(metadata.st_mode) or getattr(metadata, "st_file_attributes", 0) & 0x400:
            raise ExchangeRejected("CURRENT_LINK_OR_REPARSE_POINT")
        fd = open_snapshot_descriptor(path)
        with os.fdopen(fd, "rb") as source:
            current = os.fstat(source.fileno())
            if not stat.S_ISREG(current.st_mode):
                raise ExchangeRejected("CURRENT_NOT_REGULAR_FILE")
            if current.st_size > MAX_BYTES:
                raise ExchangeRejected("FILE_TOO_LARGE")
            data = source.read(MAX_BYTES + 1)
        digest = hashlib.sha256(data).hexdigest()
        if digest == self.last_digest:
            return ExchangeRead(None, digest, note)
        document = self.document_parser(data)
        # Invalid candidates are retried and remain errors. Adapter rejections
        # also stay visible; a duplicate never becomes another accepted update.
        self.last_digest = digest
        return ExchangeRead(document, digest, note)
