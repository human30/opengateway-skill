"""What stays on this computer: the key, the files that go in and out, and a record of paid
requests.

An agent picks the texts and paths, so a wrong or tricked choice must not send a private key
away, overwrite somebody's work or pay twice. Nothing here talks to the network.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import secrets
import tempfile
import time
from collections.abc import Iterator
from typing import Any, BinaryIO, Callable, Optional

FAILED, MAYBE_BILLED = 1, 3  # Exit codes; argparse uses 2.


class Stop(Exception):
    """Ends the command with a message. The code says whether money may have been spent."""

    def __init__(self, message: str, code: int = FAILED):
        super().__init__(message)
        self.code = code


def home() -> str:
    """The skill's own folder, the same on every system.

    Antigravity's terminal sandbox hides ~/.config, so a sandboxed command can't read the key.
    """
    return os.path.join(os.path.expanduser("~"), ".config", "opengateway")


def _write_private(path: str, text: str) -> None:
    """Replace a file in one step, readable by the user only."""
    folder = os.path.dirname(path)
    try:
        os.makedirs(folder, mode=0o700, exist_ok=True)
        fd, temporary = tempfile.mkstemp(dir=folder)
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            handle.write(text)
        os.replace(temporary, path)
    except OSError as exc:
        raise Stop(f"Can't write to {folder}: {exc.strerror}. {OUTSIDE}") from None


OUTSIDE = "If this command ran in a sandbox, run it again outside the sandbox."

# --- the key -----------------------------------------------------------------------------


def key_path() -> str:
    return os.path.join(home(), "key")


def check_key(key: str) -> str:
    if not re.fullmatch(r"[\x21-\x7e]{8,}", key):
        raise Stop(
            "That is not an API key: it is too short, or has a space or odd character in it."
        )
    return key


def read_key(login_command: str) -> str:
    key = (os.environ.get("OPENGATEWAY_API_KEY") or "").strip()
    try:
        if not key:
            with open(key_path(), encoding="utf-8") as handle:
                key = handle.read().strip()
    except (OSError, UnicodeDecodeError):
        raise Stop(
            f"No OpenGateway API key could be read. {OUTSIDE} The key and the network are out of "
            "reach in there. Otherwise the user has to enter the key once, in their own terminal "
            f"and never in the chat:\n  {login_command}"
        ) from None
    return check_key(key)


def save_key(key: str) -> None:
    _write_private(key_path(), check_key(key) + "\n")


# --- files that go in --------------------------------------------------------------------

_EXTENSIONS = {
    "image/png": "png",
    "image/jpeg": "jpg",
    "image/gif": "gif",
    "image/webp": "webp",
    "image/bmp": "bmp",
    "image/tiff": "tiff",
    "image/avif": "avif",
    "image/heic": "heic",
    "audio/mpeg": "mp3",
    "audio/wav": "wav",
    "audio/flac": "flac",
    "audio/ogg": "ogg",
    "audio/mp4": "m4a",
    "audio/aac": "aac",
    "audio/amr": "amr",
    "audio/aiff": "aiff",
    "audio/x-caf": "caf",
    "video/webm": "webm",
    "video/mp4": "mp4",
}
_MAGIC = (
    (b"\x89PNG\r\n\x1a\n", "image/png"),
    (b"\xff\xd8\xff", "image/jpeg"),
    (b"GIF87a", "image/gif"),
    (b"GIF89a", "image/gif"),
    (b"II*\x00", "image/tiff"),
    (b"MM\x00*", "image/tiff"),
    (b"ID3", "audio/mpeg"),
    (b"fLaC", "audio/flac"),
    (b"OggS", "audio/ogg"),
    (b"#!AMR", "audio/amr"),
    (b"caff\x00", "audio/x-caf"),
    (b"\x1aE\xdf\xa3", "video/webm"),
)
_PRIVATE_DIRS = frozenset({".ssh", ".gnupg", ".aws", ".azure", ".kube", ".docker", ".git"})
_SECRET_NAME = re.compile(
    r"\.env.*|id_[a-z0-9_]+|credentials.*|\.(netrc|npmrc|pypirc|git-credentials)|"
    r".*\.(pem|key|p12|pfx|kdbx|keychain-db)",
    re.IGNORECASE,
)
_SYSTEM_DIRS = (
    "/bin", "/sbin", "/usr", "/etc", "/lib", "/lib64", "/boot", "/dev", "/proc", "/sys",
    "/System", "/Library", "/Applications", "/private/etc", "/cores", "/opt/homebrew",
)  # fmt: skip


def sniff(raw: bytes) -> str:
    """The media type the bytes themselves show, or ``""`` when they are not known media."""
    for magic, mime in _MAGIC:
        if raw.startswith(magic):
            return mime
    if raw[:2] == b"BM" and raw[6:10] == b"\x00" * 4:
        return "image/bmp"
    if raw[:4] == b"RIFF":
        return {b"WEBP": "image/webp", b"WAVE": "audio/wav"}.get(raw[8:12], "")
    if raw[:4] == b"FORM" and raw[8:12] in (b"AIFF", b"AIFC"):
        return "audio/aiff"
    if raw[4:8] == b"ftyp":
        brand = raw[8:12]
        if brand in (b"avif", b"avis"):
            return "image/avif"
        if brand in (b"heic", b"heix", b"hevc", b"hevx", b"mif1", b"msf1"):
            return "image/heic"
        return "audio/mp4" if brand in (b"M4A ", b"M4B ") else "video/mp4"
    if len(raw) > 3 and raw[0] == 0xFF and raw[1] & 0xE0 == 0xE0:
        layer, version = (raw[1] >> 1) & 3, (raw[1] >> 3) & 3
        if raw[1] & 0xF6 == 0xF0:
            return "audio/aac"
        # Layers II and III only: FF FE, which would be layer I, also opens UTF-16 text.
        if layer in (1, 2) and version != 1 and raw[2] >> 4 != 0xF and (raw[2] >> 2) & 3 != 3:
            return "audio/mpeg"
    return ""


def extension(mime: str, default: str) -> str:
    return _EXTENSIONS.get(mime, default)


def _read(path: str, max_bytes: int) -> tuple[bytes, str]:
    if re.match(r"(https?|ftp)://", path, re.IGNORECASE):
        raise Stop("Web addresses are not read here. Download the file and pass its path.")
    full = os.path.abspath(os.path.expanduser(path))
    try:
        with open(full, "rb") as handle:
            raw = handle.read(max_bytes + 1)
    except OSError as exc:
        raise Stop(f"Could not read {full}: {exc.strerror}. Nothing was sent.") from None
    if len(raw) > max_bytes:
        raise Stop(f"{full} is larger than the limit of {max_bytes // 1048576} MiB.")
    return raw, full


def load_media(path: str, kinds: tuple[str, ...], max_bytes: int) -> tuple[str, bytes, str]:
    """Read ``(name, bytes, type)``. The content decides: a renamed key file is not a picture."""
    raw, full = _read(path, max_bytes)
    name, mime = os.path.basename(full), sniff(raw)
    if not mime or not mime.startswith(kinds):
        wanted = " or ".join(kind.rstrip("/") for kind in kinds)
        raise Stop(f"{name} is not a supported {wanted} file, so it was not sent.")
    return (name if "." in name else f"{name}.{extension(mime, 'bin')}"), raw, mime


def load_text(path: str) -> str:
    """Read a text file, unless its place, name or content says that it holds secrets."""
    raw, full = _read(path, 8 * 1048576)
    real = os.path.realpath(full)
    parts = {part.lower() for part in real.replace("\\", "/").split("/")}
    if (
        parts & (_PRIVATE_DIRS | {".config"})
        or _SECRET_NAME.fullmatch(os.path.basename(real))
        or _SECRET_NAME.fullmatch(os.path.basename(full))
        or b"PRIVATE KEY-----" in raw
    ):
        raise Stop(f"{full} looks like it holds secrets, so it was not sent.")
    utf16 = raw[:2] in (b"\xff\xfe", b"\xfe\xff")  # What ">" writes in Windows PowerShell.
    try:
        return raw.decode("utf-16" if utf16 else "utf-8-sig")
    except UnicodeDecodeError:
        raise Stop(f"{full} is not UTF-8 text, so it was not sent.") from None


# --- files that come out -----------------------------------------------------------------


class Target:
    """Where a result goes. Checked before anything is paid for, and never overwriting."""

    def __init__(self, out: Optional[str], prefix: str):
        self.stem, self.asked = f"{prefix}-{time.strftime('%Y%m%d-%H%M%S')}", ""
        path = os.path.abspath(os.path.expanduser(out or "."))
        base, ext = os.path.splitext(os.path.basename(path))
        if not out or os.path.isdir(path) or out.endswith(("/", os.sep)) or not ext:
            self.folder = path
        else:
            self.folder, self.stem, self.asked = os.path.dirname(path), base, ext[1:].lower()
        self._refuse_unsafe(os.path.basename(path))
        try:
            os.makedirs(self.folder, exist_ok=True)
            with tempfile.TemporaryFile(dir=self.folder):
                pass
        except OSError as exc:
            raise Stop(
                f"Can't write to {self.folder}: {exc.strerror}. Nothing was sent. "
                "Pass --out with a folder in the user's workspace."
            ) from None

    def _refuse_unsafe(self, name: str) -> None:
        real = os.path.realpath(self.folder)
        skill = os.path.dirname(os.path.dirname(os.path.realpath(__file__)))
        if (real + os.sep).startswith(skill + os.sep):
            raise Stop(
                "Results don't belong in the skill's own folder. Nothing was sent. "
                "Pass --out with a folder in the user's workspace."
            )
        parts = {part.lower() for part in real.replace("\\", "/").split("/")}
        system = any(real == d or real.startswith(d + "/") for d in _SYSTEM_DIRS)
        windows = re.match(r"[a-z]:[\\/](windows|program files|programdata)", real, re.IGNORECASE)
        library = os.path.join(os.path.realpath(os.path.expanduser("~")), "Library") + os.sep
        cloud = (library + "Mobile Documents", library + "CloudStorage")
        in_library = (real + os.sep).startswith(library) and not real.startswith(cloud)
        if system or windows or in_library or parts & _PRIVATE_DIRS or name.startswith("."):
            raise Stop(
                f"Results are not saved in system or credential folders ({self.folder}). "
                "Nothing was sent."
            )

    def create(self, ext: str) -> tuple[BinaryIO, str]:
        """Open a file that did not exist and return ``(handle, path)``."""
        stem = re.sub(r"[^\w.\- ]+", "_", self.stem).strip(" .")[:80] or "result"
        for number in range(1, 10000):
            suffix = "" if number == 1 else f"-{number}"
            path = os.path.join(self.folder, f"{stem}{suffix}.{ext}")
            try:
                return open(path, "xb"), path
            except FileExistsError:
                continue
        raise Stop(f"No free file name left for {stem} in {self.folder}.")

    def save(self, raw: bytes, ext: str) -> str:
        handle, path = self.create(ext)
        with handle:
            handle.write(raw)
        return path


# --- the record of paid requests ---------------------------------------------------------

_HOUR = 3600.0
_SAME_FOR = {"video": 24 * _HOUR}  # How long a request counts as "the same again".
_KEPT_FOR = {"video": 30 * 24 * _HOUR}


def _records() -> str:
    return os.path.join(home(), "requests")


def _load(path: str) -> Optional[dict[str, Any]]:
    try:
        with open(path, encoding="utf-8") as handle:
            record = json.load(handle)
    except (OSError, ValueError):
        return None
    return record if isinstance(record, dict) and "at" in record else None


def _every_record() -> Iterator[tuple[str, dict[str, Any]]]:
    try:
        names = os.listdir(_records())
    except OSError:
        return
    for name in names:
        path = os.path.join(_records(), name)
        record = _load(path) if name.endswith(".json") else None
        if record:
            yield path, record


def _forget(path: str) -> None:
    try:
        os.unlink(path)
    except OSError:
        pass


def ago(then: float) -> str:
    minutes = int((time.time() - then) // 60)
    return f"{minutes} min ago" if minutes else "less than a minute ago"


def fingerprint(*parts: Any) -> str:
    digest = hashlib.sha256()
    for part in parts:
        raw = part if isinstance(part, bytes) else json.dumps(part, sort_keys=True).encode()
        digest.update(str(len(raw)).encode() + b":" + raw)
    return digest.hexdigest()[:40]


def once(
    kind: str,
    request: list[Any],
    work: Callable[[], dict[str, Any]],
    *,
    again: bool = False,
    fixed: bool = False,
) -> tuple[dict[str, Any], bool]:
    """Do paid ``work`` unless the same request was made just before; return ``(result, new)``.

    A finished request gives its result again. One that never got an answer stops here, because
    it may have been billed. ``again`` goes past both; with ``fixed``, for requests that always
    have the same result, only past the second.
    """
    for path, record in _every_record():
        if time.time() - record["at"] > _KEPT_FOR.get(record.get("kind", ""), 24 * _HOUR):
            _forget(path)
    path = os.path.join(_records(), f"{kind}-{fingerprint(*request)}.json")
    old = _load(path)
    if old and time.time() - old["at"] < _SAME_FOR.get(kind, _HOUR):
        result = old.get("result") or {}
        if old["state"] == "done" and (fixed or not again):
            # A lost file is made anew, except a video: its job can still be fetched for free.
            if kind == "video" or all(map(os.path.isfile, result.get("saved_to") or [])):
                note = f"Same request as {ago(old['at'])}: this is its result, nothing was billed "
                return dict(result, note=note + "now. --again makes a new one."), False
        if old["state"] == "sent" and not again:
            raise _unanswered(old["at"])
    _forget(path)
    try:
        os.makedirs(_records(), mode=0o700, exist_ok=True)
        # "x" lets only one of two commands that start together go on.
        with open(path, "x", encoding="utf-8") as handle:
            json.dump({"kind": kind, "at": time.time(), "state": "sent"}, handle)
    except FileExistsError:
        raise _unanswered(time.time()) from None
    except OSError as exc:
        raise Stop(f"Can't write to {_records()}: {exc.strerror}. {OUTSIDE}") from None
    try:
        result = work()
    except Stop as stop:
        if stop.code != MAYBE_BILLED:
            _forget(path)
        raise
    record = {"kind": kind, "at": time.time(), "state": "done", "result": result}
    _write_private(path, json.dumps(record, ensure_ascii=False))
    return result, True


def _unanswered(then: float) -> Stop:
    return Stop(
        f"The same request was sent {ago(then)} and its answer has not arrived. If that command "
        "is still running, wait for it. If it was cut off, it may have been billed: tell the user, "
        "and send it once more with --again only if they want that.",
        MAYBE_BILLED,
    )


# --- chats that can be carried on --------------------------------------------------------

KEPT_HOURS = 24


def _talk(talk_id: str) -> str:
    return os.path.join(home(), "conversations", f"{talk_id}.json")


def read_talk(talk_id: str) -> list[dict[str, Any]]:
    """The turns up to ``talk_id``, oldest first.

    Every answer is a record of its own that names the one before it. A record never changes: the
    earlier turns go out again exactly as before, which is what the models' caches need, a repeated
    command stays the same request, and two questions after one answer don't mix.
    """
    _forget_old_talks()
    turns: list[dict[str, Any]] = []
    after = talk_id
    while after or not turns:
        try:
            if not re.fullmatch(r"[0-9a-f]{16}", after):
                raise ValueError(after)
            with open(_talk(after), encoding="utf-8") as handle:
                turns.insert(0, json.load(handle))
            os.utime(_talk(after))  # All of them live as long as the newest.
        except (OSError, ValueError):
            raise Stop(
                f"This computer has no conversation {talk_id!r}. They are kept for {KEPT_HOURS} "
                "hours after the last answer. Nothing was sent. Leave --continue out and put what "
                "was said before into the prompt."
            ) from None
        after = turns[0]["after"]
    return turns


def keep_talk(after: str, turn: dict[str, Any]) -> str:
    """Keep a turn, readable by this user only, and return the ID to carry on from."""
    _forget_old_talks()
    talk_id = secrets.token_hex(8)
    _write_private(_talk(talk_id), json.dumps(dict(turn, after=after), ensure_ascii=False))
    return talk_id


def _forget_old_talks() -> None:
    folder = os.path.dirname(_talk(""))
    try:
        for name in os.listdir(folder):
            path = os.path.join(folder, name)
            if time.time() - os.stat(path).st_mtime > KEPT_HOURS * _HOUR:
                _forget(path)
    except OSError:
        pass  # No folder yet, or another command was faster.


def videos() -> list[dict[str, Any]]:
    """The video orders made from this computer, newest first."""
    found = [r for _, r in _every_record() if r.get("kind") == "video"]
    return sorted(found, key=lambda record: -record["at"])


def update_video(job_id: str, *, over: bool = False, **fields: Any) -> None:
    for path, record in _every_record():
        if record.get("kind") == "video" and (record.get("result") or {}).get("job_id") == job_id:
            record["result"].update(fields)
            record["state"] = "over" if over else record["state"]
            _write_private(path, json.dumps(record, ensure_ascii=False))
