"""Official Instagram data export ("Exporter vos informations"): parser, storage and writer.

Format reference: docs/EXPORT_FORMAT.md. The upload is read in memory (never
extracted to disk), members are found by file name in any folder layout, and
every known variant is accepted: bare arrays or ``relationships_*`` wrappers,
usernames in ``value`` / ``title`` / the profile URL (``/_u/<name>``), 2025+
``label_values`` records, the 2020 ``connections.json``, and Meta's mojibake.

``write_export_zip`` builds an export-like ZIP (tests, demo mode through
``fake_instagram``) with the same layout and quirks as a real one.
"""
from __future__ import annotations

import io
import json
import re
import sqlite3
import zipfile
import zlib
from dataclasses import dataclass, field
from pathlib import PurePosixPath
from typing import Any, Iterable, Iterator
from urllib.parse import unquote

from . import accounts, db, util
from .errors import UserError

# --------------------------------------------------------------------------- #
# Limits, vocabulary, messages
# --------------------------------------------------------------------------- #
MAX_ARCHIVE_BYTES = 500 * 1024 * 1024        # uploaded file
MAX_MEMBER_BYTES = 50 * 1024 * 1024          # each parsed member, decompressed
MAX_TOTAL_READ_BYTES = 200 * 1024 * 1024     # all parsed members of one upload, decompressed
_MAX_NESTING = 1                             # a .zip inside the .zip is opened, not deeper
_MAX_DEPTH = 8                               # recursion bound when searching JSON trees

KINDS: tuple[str, ...] = ("follower", "following", "pending_sent", "recent_request", "recently_unfollowed",
                          "close_friend", "blocked", "restricted", "hide_story_from")
CORE_KINDS: tuple[str, ...] = ("follower", "following")

# File stem (lowercase, no extension, curly apostrophes normalized) -> kind.
_STEM_KINDS: tuple[tuple[re.Pattern[str], str], ...] = tuple(
    (re.compile(pattern), kind) for pattern, kind in (
        (r"followers(?:_\d+)?", "follower"),
        (r"following(?:_\d+)?", "following"),
        (r"pending_follow_requests(?:_\d+)?", "pending_sent"),
        (r"recent_follow_requests(?:_\d+)?", "recent_request"),
        (r"recently_unfollowed_(?:profiles|accounts|users)(?:_\d+)?", "recently_unfollowed"),
        (r"close_friends(?:_\d+)?", "close_friend"),
        (r"blocked_(?:profiles|accounts|users)(?:_\d+)?", "blocked"),
        (r"restricted_(?:profiles|accounts|users)(?:_\d+)?", "restricted"),
        (r"hide_story_from(?:_\d+)?", "hide_story_from"),
    )
)

# Top-level wrapper keys -> kind. Other ``relationships_*`` keys (received requests,
# removed suggestions, favourites, hashtags) are known and deliberately ignored.
_KEY_KINDS: dict[str, str] = {
    "relationships_followers": "follower",
    "relationships_following": "following",
    "relationships_follow_requests_sent": "pending_sent",
    "relationships_permanent_follow_requests": "recent_request",
    "relationships_unfollowed_users": "recently_unfollowed",
    "relationships_close_friends": "close_friend",
    "relationships_blocked_users": "blocked",
    "relationships_restricted_users": "restricted",
    "relationships_hide_stories_from": "hide_story_from",
}

# Export of 2020 and before: connections.json = {key: {username: ISO date}}.
_LEGACY_KEYS: dict[str, str] = {
    "followers": "follower",
    "following": "following",
    "follow_requests_sent": "pending_sent",
    "close_friends": "close_friend",
    "blocked_users": "blocked",
    "restricted_users": "restricted",
    "hide_story_from": "hide_story_from",
}

def _fold_label(label: str) -> str:
    return util.fold(label).replace("\u2019", "'").strip().rstrip(":").strip()


# Labels / keys meaning "username": Meta localizes them in the account's language.
_USERNAME_LABELS = frozenset(_fold_label(label) for label in (
    "Username", "User name", "Nom d'utilisateur", "Benutzername", "Nombre de usuario", "Nome utente",
    "Gebruikersnaam", "Nazwa użytkownika", "Nome de usuário", "Nome de utilizador", "Kullanıcı adı",
    "Brugernavn", "Användarnamn", "Brukernavn", "Käyttäjänimi", "Uživatelské jméno", "Nama pengguna",
    "Tên người dùng", "Имя пользователя", "ユーザーネーム", "用户名", "사용자 이름", "اسم المستخدم",
))

_USERNAME_RE = re.compile(r"[a-z0-9._]{1,30}")
_PROFILE_URL_RE = re.compile(r"https?://(?:www\.|m\.)?instagram\.com/(?:_u/)?([^/?#\s]+)/?(?:[?#].*)?",
                             re.IGNORECASE)
_RESERVED_PATHS = frozenset({"_n", "_u", "about", "accounts", "challenge", "developer", "direct", "explore",
                             "legal", "p", "privacy", "reel", "reels", "stories", "tv", "web"})
_OWNER_NAME_RE = re.compile(r"instagram-([a-z0-9._]{1,30})-\d{4}-\d{2}-\d{2}", re.IGNORECASE)
_PART_RE = re.compile(r"_(\d+)$")

HTML_MESSAGE = "Ton export est au format HTML. Redemande-le au format JSON (voir le guide)."
NO_RELATIONS_MESSAGE = (
    "Je ne trouve ni tes abonnés ni tes abonnements dans ce fichier. Dépose le .zip reçu d'Instagram "
    "tel quel, demandé au format JSON avec « Abonnés et abonnements » coché et la période "
    "« Depuis le début » (voir le guide)."
)
NOT_EXPORT_MESSAGE = "Ce fichier n'est pas un export Instagram. Dépose le .zip reçu d'Instagram (voir le guide)."
EMPTY_MESSAGE = "Le fichier envoyé est vide."
BAD_ZIP_MESSAGE = "Ce fichier .zip est illisible ou incomplet. Retélécharge-le depuis Instagram."
BAD_JSON_MESSAGE = "Le fichier « {name} » est illisible (JSON invalide). Retélécharge ton export depuis Instagram."
TOO_BIG_MESSAGE = ("Ce fichier est trop volumineux (500 Mo maximum). Lors de l'export, coche seulement "
                   "« Abonnés et abonnements ».")
MEMBER_TOO_BIG_MESSAGE = "Le fichier « {name} » de ton export est anormalement volumineux : import annulé."


class ExportFormatError(UserError):
    """The upload is not a usable Instagram export (HTTP 400, French message for the UI)."""

    kind = "export_format"
    default_message = NOT_EXPORT_MESSAGE


# --------------------------------------------------------------------------- #
# Text helpers
# --------------------------------------------------------------------------- #
def fix_mojibake(text: str) -> str:
    """Undo Meta's byte-per-character escaping ('Ã©' -> 'é'); any other string is returned unchanged."""
    if not text or text.isascii() or any(ord(c) > 0xFF for c in text):
        return text
    try:
        return text.encode("latin-1").decode("utf-8")
    except UnicodeDecodeError:
        return text


def _fix_tree(obj: Any) -> Any:
    if isinstance(obj, str):
        return fix_mojibake(obj)
    if isinstance(obj, list):
        return [_fix_tree(v) for v in obj]
    if isinstance(obj, dict):
        return {fix_mojibake(k) if isinstance(k, str) else k: _fix_tree(v) for k, v in obj.items()}
    return obj


def clean_username(value: Any) -> str | None:
    """'@Lea.Voyages ' -> 'lea.voyages'; None when the value cannot be an Instagram username."""
    if not isinstance(value, str):
        return None
    name = value.strip().lstrip("@").lower()
    return name if _USERNAME_RE.fullmatch(name) and name.strip(".") else None


def username_from_url(value: Any) -> str | None:
    """Username of an instagram.com profile URL, plain or '/_u/' form; None for any other URL."""
    if not isinstance(value, str):
        return None
    match = _PROFILE_URL_RE.fullmatch(value.strip())
    if not match:
        return None
    segment = unquote(match.group(1))
    return None if segment.lower() in _RESERVED_PATHS else clean_username(segment)


def _is_username_label(label: Any) -> bool:
    return isinstance(label, str) and _fold_label(label) in _USERNAME_LABELS


def _timestamp(value: Any) -> int | None:
    """Unix seconds from an int/float/str (ISO dates and milliseconds accepted); None if unusable."""
    if value is None or isinstance(value, bool):
        return None
    try:
        if isinstance(value, (int, float)):
            ts = int(value)
        elif isinstance(value, str) and value.strip():
            text = value.strip()
            ts = int(text) if text.isdigit() else util.iso_to_ts(text)
        else:
            return None
    except (ValueError, OverflowError):
        return None
    if ts > 100_000_000_000:          # milliseconds
        ts //= 1000
    return ts if ts > 0 else None


def _stem_kind(stem: str) -> str | None:
    for pattern, kind in _STEM_KINDS:
        if pattern.fullmatch(stem):
            return kind
    return None


def _normalize_stem(name: str) -> str:
    return PurePosixPath(name).stem.lower().replace("\u2019", "'")


def _part_number(stem: str) -> int | None:
    match = _PART_RE.search(stem)
    return int(match.group(1)) if match else None


def _owner_from_name(name: str) -> str | None:
    match = _OWNER_NAME_RE.search(name or "")
    return clean_username(match.group(1)) if match else None


# --------------------------------------------------------------------------- #
# Records
# --------------------------------------------------------------------------- #
Entry = tuple[str, int | None]   # (username, unix timestamp)


def _string_list_entries(record: dict) -> list[Entry]:
    """Classic records ({title, string_list_data: [{href, value, timestamp}]}) and title-only ones."""
    items = [i for i in record.get("string_list_data") or [] if isinstance(i, dict)]
    record_ts = _timestamp(record.get("timestamp"))
    title = record.get("title")
    if not items:
        name = clean_username(title) or username_from_url(record.get("href"))
        return [(name, record_ts)] if name else []
    entries: list[Entry] = []
    for item in items:
        name = (clean_username(item.get("value")) or username_from_url(item.get("value"))
                or username_from_url(item.get("href")))
        if name is None and len(items) == 1:
            name = clean_username(title)
        if name:
            entries.append((name, _timestamp(item.get("timestamp")) or record_ts))
    return entries


def _labelled(node: Any, depth: int = 0) -> Iterator[dict]:
    """Every dict of a label_values tree (entries may nest under 'dict' / 'vec')."""
    if depth > _MAX_DEPTH:
        return
    if isinstance(node, list):
        for item in node:
            yield from _labelled(item, depth + 1)
    elif isinstance(node, dict):
        yield node
        for key in ("dict", "vec"):
            if isinstance(node.get(key), (list, dict)):
                yield from _labelled(node[key], depth + 1)


def _label_values_entries(record: dict) -> list[Entry]:
    """2025+ records: {timestamp, label_values: [{label, value, href}…]} with localized labels."""
    entries = list(_labelled(record.get("label_values")))
    ts = _timestamp(record.get("timestamp"))
    if ts is None:
        ts = next((t for t in (_timestamp(e.get("timestamp_value")) for e in entries) if t is not None), None)
    name = next((n for e in entries
                 if (n := username_from_url(e.get("href")) or username_from_url(e.get("value")))), None)
    if name is None:
        name = next((n for e in entries
                     if _is_username_label(e.get("label")) and (n := clean_username(e.get("value")))), None)
    if name is None:
        shaped = {n for n in (clean_username(e.get("value")) for e in entries) if n}
        name = shaped.pop() if len(shaped) == 1 else clean_username(record.get("title"))
    return [(name, ts)] if name else []


def _record_entries(record: Any) -> list[Entry]:
    if isinstance(record, str):
        name = clean_username(record) or username_from_url(record)
        return [(name, None)] if name else []
    if not isinstance(record, dict):
        return []
    if isinstance(record.get("string_list_data"), list):
        return _string_list_entries(record)
    if isinstance(record.get("label_values"), list):
        return _label_values_entries(record)
    name = (clean_username(record.get("username")) or clean_username(record.get("value"))
            or username_from_url(record.get("href")) or clean_username(record.get("title")))
    return [(name, _timestamp(record.get("timestamp")))] if name else []


def _looks_like_records(doc: Any) -> bool:
    return isinstance(doc, list) and any(
        isinstance(r, dict) and ("string_list_data" in r or "label_values" in r) for r in doc)


def _relation_lists(doc: Any, kind_hint: str | None) -> list[tuple[str, list]]:
    """[(kind, records)] found in one JSON document."""
    if isinstance(doc, list):
        return [(kind_hint, doc)] if kind_hint else []
    if not isinstance(doc, dict):
        return []
    found = [(_KEY_KINDS[key], value) for key, value in doc.items()
             if key in _KEY_KINDS and isinstance(value, list)]
    if found or kind_hint is None or any(str(key).startswith("relationships_") for key in doc):
        return found
    # Unknown wrapper around a single list: trust the file name.
    lists = [value for value in doc.values() if isinstance(value, list)]
    return [(kind_hint, lists[0])] if len(lists) == 1 else []


def _find_values(node: Any, key: str, depth: int = 0) -> Iterator[Any]:
    if depth > _MAX_DEPTH:
        return
    if isinstance(node, dict):
        for k, v in node.items():
            if k == key:
                yield v
            yield from _find_values(v, key, depth + 1)
    elif isinstance(node, list):
        for item in node:
            yield from _find_values(item, key, depth + 1)


def _owner_from_doc(doc: Any) -> str | None:
    """Username in personal_information.json (classic or label_values) or the ≤ 2020 profile.json."""
    for smd in _find_values(doc, "string_map_data"):
        if isinstance(smd, dict):
            for label, entry in smd.items():
                if _is_username_label(label) and isinstance(entry, dict):
                    if name := clean_username(entry.get("value")):
                        return name
    for tree in _find_values(doc, "label_values"):
        for entry in _labelled(tree):
            if _is_username_label(entry.get("label")) and (name := clean_username(entry.get("value"))):
                return name
    return clean_username(doc.get("username")) if isinstance(doc, dict) else None


# --------------------------------------------------------------------------- #
# Parsed result
# --------------------------------------------------------------------------- #
@dataclass
class ParsedExport:
    relations: dict[str, dict[str, int | None]] = field(default_factory=dict)   # kind -> {username: ts}
    owner_username: str | None = None
    single_json: bool = False                       # uploaded as one .json file (not a ZIP)
    continuation_kinds: set[str] = field(default_factory=set)   # "followers_2.json"…: add to previous import
    skipped: int = 0                                # records whose username could not be read

    def add(self, kind: str, entries: Iterable[Entry]) -> None:
        """Merge entries into a kind (the kind counts as found even when empty); latest timestamp wins."""
        bucket = self.relations.setdefault(kind, {})
        for name, ts in entries:
            old = bucket.get(name)
            bucket[name] = ts if old is None else (old if ts is None else max(old, ts))

    def add_records(self, kind: str, records: list) -> None:
        entries: list[Entry] = []
        for record in records:
            found = _record_entries(record)
            if not found:
                self.skipped += 1
            entries.extend(found)
        self.add(kind, entries)

    def merge(self, other: "ParsedExport") -> None:
        for kind, rows in other.relations.items():
            self.add(kind, rows.items())
        self.skipped += other.skipped
        self.owner_username = self.owner_username or other.owner_username

    def has_core(self) -> bool:
        return any(kind in self.relations for kind in CORE_KINDS)

    def counts(self) -> dict[str, int]:
        return {kind: len(self.relations[kind]) for kind in KINDS if kind in self.relations}


def _add_legacy(parsed: ParsedExport, doc: Any) -> bool:
    """connections.json (≤ 2020): {"followers": {"name": "ISO date"}, ...}. True if it matched."""
    if not isinstance(doc, dict):
        return False
    matched = False
    for key, kind in _LEGACY_KEYS.items():
        value = doc.get(key)
        if not isinstance(value, dict):
            continue
        matched = True
        entries: list[Entry] = []
        for name, date in value.items():
            if username := clean_username(name):
                entries.append((username, _timestamp(date)))
            else:
                parsed.skipped += 1
        parsed.add(kind, entries)
    return matched


def _decode_json(raw: bytes, name: str) -> Any:
    try:
        return _fix_tree(json.loads(raw.decode("utf-8-sig")))
    except (UnicodeDecodeError, ValueError, RecursionError) as exc:
        raise ExportFormatError(BAD_JSON_MESSAGE.format(name=name)) from exc


def _is_html(data: bytes) -> bool:
    head = data[:512].lstrip(b"\xef\xbb\xbf \t\r\n").lower()
    return head.startswith((b"<!doctype html", b"<html"))


# --------------------------------------------------------------------------- #
# ZIP archives
# --------------------------------------------------------------------------- #
@dataclass
class _Member:
    info: zipfile.ZipInfo
    path: str
    folders: tuple[str, ...]      # lowercase folder names, outermost first
    name: str                     # file name as in the archive
    stem: str
    suffix: str

    @property
    def in_relations_folder(self) -> bool:
        return "followers_and_following" in self.folders

    @property
    def in_threads_folder(self) -> bool:
        return "threads" in self.folders


def _members(zf: zipfile.ZipFile) -> list[_Member]:
    members = []
    for info in zf.infolist():
        path = info.filename.replace("\\", "/")
        pure = PurePosixPath(path)
        folders = tuple(p.lower() for p in pure.parts[:-1])
        if info.is_dir() or not pure.name or "__macosx" in folders or pure.name.startswith("._"):
            continue
        members.append(_Member(info, path, folders, pure.name, _normalize_stem(pure.name), pure.suffix.lower()))
    return members


class _Reader:
    """Reads ZIP members within the per-member and per-upload decompressed size budgets."""

    def __init__(self) -> None:
        self.total = 0

    def read(self, zf: zipfile.ZipFile, member: _Member) -> bytes:
        too_big = ExportFormatError(MEMBER_TOO_BIG_MESSAGE.format(name=member.name))
        if member.info.file_size > MAX_MEMBER_BYTES:
            raise too_big
        try:
            with zf.open(member.info) as fh:
                raw = fh.read(MAX_MEMBER_BYTES + 1)       # never trust the declared size
        except (zipfile.BadZipFile, RuntimeError, NotImplementedError, EOFError, OSError, zlib.error) as exc:
            raise ExportFormatError(BAD_ZIP_MESSAGE) from exc
        if len(raw) > MAX_MEMBER_BYTES:
            raise too_big
        self.total += len(raw)
        if self.total > MAX_TOTAL_READ_BYTES:
            raise ExportFormatError(TOO_BIG_MESSAGE)
        return raw

    def json(self, zf: zipfile.ZipFile, member: _Member) -> Any:
        return _decode_json(self.read(zf, member), member.name)


def _read_relation_files(zf: zipfile.ZipFile, members: list[_Member], parsed: ParsedExport, reader: _Reader) -> None:
    candidates = [m for m in members if m.suffix == ".json" and _stem_kind(m.stem)]
    # Lists in a followers_and_following folder win; this also excludes Threads' followers.json.
    selected = [m for m in candidates if m.in_relations_folder] or [m for m in candidates if not m.in_threads_folder]
    for member in sorted(selected, key=lambda m: m.path):
        kind_hint = _stem_kind(member.stem)
        try:
            doc = reader.json(zf, member)
        except ExportFormatError:
            if kind_hint in CORE_KINDS:
                raise
            continue                                  # a broken optional list is not worth failing for
        for kind, records in _relation_lists(doc, kind_hint):
            parsed.add_records(kind, records)


def _read_legacy_connections(zf: zipfile.ZipFile, members: list[_Member], parsed: ParsedExport,
                             reader: _Reader) -> None:
    for member in members:
        if member.suffix == ".json" and member.stem == "connections" and not member.in_threads_folder:
            try:
                _add_legacy(parsed, reader.json(zf, member))
            except ExportFormatError:
                continue


def _read_owner(zf: zipfile.ZipFile, members: list[_Member], reader: _Reader) -> str | None:
    infos = sorted((m for m in members if m.suffix == ".json" and m.stem == "personal_information"),
                   key=lambda m: (not {"personal_information", "account_information"} & set(m.folders), m.path))
    profiles = [m for m in members if m.suffix == ".json" and m.stem == "profile" and len(m.folders) <= 1]
    for member in [*infos, *profiles]:
        try:
            if name := _owner_from_doc(reader.json(zf, member)):
                return name
        except ExportFormatError:
            continue
    for member in members:                       # top folder named like the archive
        if member.folders and (name := _owner_from_name(member.folders[0])):
            return name
    return None


def _looks_like_html_export(members: list[_Member]) -> bool:
    html = [m for m in members if m.suffix in (".html", ".htm")]
    if not html:
        return False
    if any(_stem_kind(m.stem) in CORE_KINDS for m in html):
        return True
    return not any(m.suffix == ".json" for m in members)


def _parse_zip(data: bytes, filename: str, *, depth: int = 0, reader: _Reader | None = None) -> ParsedExport:
    reader = reader or _Reader()
    try:
        zf = zipfile.ZipFile(io.BytesIO(data))
    except (zipfile.BadZipFile, zipfile.LargeZipFile, OSError, ValueError, EOFError) as exc:
        raise ExportFormatError(BAD_ZIP_MESSAGE) from exc
    with zf:
        members = _members(zf)
        parsed = ParsedExport()
        _read_relation_files(zf, members, parsed, reader)
        if not parsed.has_core():
            _read_legacy_connections(zf, members, parsed, reader)
        parsed.owner_username = _read_owner(zf, members, reader) or _owner_from_name(filename)
        html_inside = _looks_like_html_export(members)
        if not parsed.has_core() and depth < _MAX_NESTING:
            for member in (m for m in members if m.suffix == ".zip"):
                try:
                    inner = _parse_zip(reader.read(zf, member), member.name, depth=depth + 1, reader=reader)
                except ExportFormatError as exc:
                    html_inside = html_inside or exc.message == HTML_MESSAGE
                    continue
                parsed.merge(inner)
                break
    if not parsed.has_core():
        raise ExportFormatError(HTML_MESSAGE if html_inside else NO_RELATIONS_MESSAGE)
    return parsed


# --------------------------------------------------------------------------- #
# Single JSON files
# --------------------------------------------------------------------------- #
def _parse_json_file(data: bytes, filename: str) -> ParsedExport:
    name = PurePosixPath(filename.replace("\\", "/")).name or "export.json"
    stem = _normalize_stem(name)
    if len(data) > MAX_MEMBER_BYTES:
        raise ExportFormatError(MEMBER_TOO_BIG_MESSAGE.format(name=name))
    doc = _decode_json(data, name)
    parsed = ParsedExport(single_json=True)
    if stem == "connections" and _add_legacy(parsed, doc):
        return parsed
    kind_hint = _stem_kind(stem)
    if kind_hint is None and _looks_like_records(doc):
        kind_hint = "follower"          # the only bare-array list of an export is followers_N.json
    part = _part_number(stem)
    for kind, records in _relation_lists(doc, kind_hint):
        parsed.add_records(kind, records)
        if kind == kind_hint and part is not None and part >= 2:
            parsed.continuation_kinds.add(kind)
    if not parsed.relations:
        raise ExportFormatError(NO_RELATIONS_MESSAGE if stem == "personal_information" else NOT_EXPORT_MESSAGE)
    parsed.owner_username = _owner_from_name(filename)
    return parsed


def parse_export(data: bytes, filename: str) -> ParsedExport:
    """Parse an uploaded export (ZIP or single JSON) without touching the database."""
    if not data:
        raise ExportFormatError(EMPTY_MESSAGE)
    if len(data) > MAX_ARCHIVE_BYTES:
        raise ExportFormatError(TOO_BIG_MESSAGE)
    lower = (filename or "").lower()
    if data[:4] in (b"PK\x03\x04", b"PK\x05\x06") or lower.endswith(".zip"):
        return _parse_zip(data, filename or "")
    if _is_html(data) or lower.endswith((".html", ".htm")):
        raise ExportFormatError(HTML_MESSAGE)
    if lower.endswith(".json") or data.lstrip(b"\xef\xbb\xbf \t\r\n")[:1] in (b"{", b"["):
        return _parse_json_file(data, filename or "export.json")
    raise ExportFormatError(NOT_EXPORT_MESSAGE)


# --------------------------------------------------------------------------- #
# Storage
# --------------------------------------------------------------------------- #
def import_export(data: bytes, filename: str) -> dict:
    """Parse an upload, store it as the current import (replacing the previous one) -> ImportSummary."""
    parsed = parse_export(data, filename)
    with db.connection() as conn:
        import_id = store_import(conn, parsed, filename)
        return import_summary(conn, _import_row(conn, import_id))


def store_import(conn: sqlite3.Connection, parsed: ParsedExport, filename: str) -> int:
    """Insert one export_imports row + its relations and delete older imports. Returns the import id.

    A single .json upload keeps the lists it does not contain from the previous import
    (followers_1.json then following.json), and "followers_2.json"… add to its followers.
    """
    relations = {kind: dict(rows) for kind, rows in parsed.relations.items()}
    owner = parsed.owner_username
    if parsed.single_json:
        previous = latest_import(conn)
        if previous is not None:
            for kind, rows in _load_relations(conn, previous["id"]).items():
                if kind not in relations:
                    relations[kind] = rows
                elif kind in parsed.continuation_kinds:
                    merged = ParsedExport(relations={kind: rows})
                    merged.add(kind, relations[kind].items())
                    relations[kind] = merged.relations[kind]
            owner = owner or previous["owner_username"]
    if not any(kind in relations for kind in CORE_KINDS):
        raise ExportFormatError(NO_RELATIONS_MESSAGE)
    counts = {kind: len(relations[kind]) for kind in KINDS if kind in relations}
    cur = conn.execute(
        "INSERT INTO export_imports (imported_at, filename, owner_username, counts_json) VALUES (?, ?, ?, ?)",
        (util.now_iso(), _display_filename(filename), owner, util.json_dumps(counts)),
    )
    import_id = int(cur.lastrowid)
    conn.executemany(
        "INSERT INTO export_relations (import_id, kind, username, timestamp) VALUES (?, ?, ?, ?)",
        [(import_id, kind, name, ts) for kind in KINDS for name, ts in relations.get(kind, {}).items()],
    )
    conn.execute("DELETE FROM export_relations WHERE import_id <> ?", (import_id,))
    conn.execute("DELETE FROM export_imports WHERE id <> ?", (import_id,))
    return import_id


def latest_import(conn: sqlite3.Connection) -> sqlite3.Row | None:
    return conn.execute("SELECT * FROM export_imports ORDER BY id DESC LIMIT 1").fetchone()


def export_status(conn: sqlite3.Connection) -> dict | None:
    """ImportSummary of the current import, or None."""
    row = latest_import(conn)
    return import_summary(conn, row) if row is not None else None


def delete_imports(conn: sqlite3.Connection) -> None:
    conn.execute("DELETE FROM export_relations")
    conn.execute("DELETE FROM export_imports")


def import_summary(conn: sqlite3.Connection, row: sqlite3.Row) -> dict:
    """ImportSummary (SPEC §7.2); owner_matches and matched reflect the accounts known right now."""
    owner = row["owner_username"]
    return {
        "id": row["id"],
        "imported_at": row["imported_at"],
        "filename": row["filename"],
        "owner_username": owner,
        "owner_matches": _owner_matches(conn, owner),
        "counts": util.json_loads(row["counts_json"], {}) or {},
        "matched": _matched_counts(conn, row["id"]),
    }


def _import_row(conn: sqlite3.Connection, import_id: int) -> sqlite3.Row:
    return conn.execute("SELECT * FROM export_imports WHERE id = ?", (import_id,)).fetchone()


def _load_relations(conn: sqlite3.Connection, import_id: int) -> dict[str, dict[str, int | None]]:
    result: dict[str, dict[str, int | None]] = {}
    for r in conn.execute("SELECT kind, username, timestamp FROM export_relations WHERE import_id = ?",
                          (import_id,)):
        result.setdefault(r["kind"], {})[r["username"]] = r["timestamp"]
    counts = util.json_loads(
        conn.execute("SELECT counts_json FROM export_imports WHERE id = ?", (import_id,)).fetchone()[0], {}) or {}
    for kind in counts:                       # lists found empty stay "found"
        if kind in KINDS:
            result.setdefault(kind, {})
    return result


def _owner_matches(conn: sqlite3.Connection, owner: str | None) -> bool | None:
    if not owner:
        return None
    me = accounts.get_me_pk(conn)
    if me is None:
        return None
    names = {r[0].lower() for r in conn.execute(
        "SELECT username FROM accounts WHERE pk = ? UNION SELECT username FROM username_history WHERE pk = ?",
        (me, me))}
    return owner.lower() in names if names else None


def _matched_counts(conn: sqlite3.Connection, import_id: int) -> dict[str, int]:
    """How many follower / following usernames are known accounts (current or past usernames)."""
    known = {r[0].lower() for r in conn.execute(
        "SELECT username FROM accounts UNION SELECT username FROM username_history")}
    matched = {}
    for kind in CORE_KINDS:
        names = conn.execute("SELECT username FROM export_relations WHERE import_id = ? AND kind = ?",
                             (import_id, kind)).fetchall()
        matched[kind] = sum(1 for (name,) in names if name in known)
    return matched


def _display_filename(filename: str) -> str:
    name = PurePosixPath((filename or "").replace("\\", "/")).name.strip()
    return (name or "export")[:200]


# --------------------------------------------------------------------------- #
# Writer (tests, demo mode)
# --------------------------------------------------------------------------- #
_FOLLOWERS_PER_FILE = 5000      # followers per followers_N.json (tests lower it to exercise the split)
_START_HERE_HTML = (
    '<!DOCTYPE html><html lang="en"><head><meta charset="utf-8"><title>Your information</title></head>'
    "<body><h1>Your information</h1><p>Open the JSON files in the folders of this archive.</p></body></html>"
)


def _meta_encode(obj: Any) -> Any:
    """Reproduce Meta's mojibake: every UTF-8 byte of a string becomes one code point."""
    if isinstance(obj, str):
        return obj.encode("utf-8").decode("latin-1")
    if isinstance(obj, list):
        return [_meta_encode(v) for v in obj]
    if isinstance(obj, dict):
        return {_meta_encode(k): _meta_encode(v) for k, v in obj.items()}
    return obj


def _meta_json(obj: Any) -> bytes:
    """JSON exactly like Meta writes it: mojibake + \\u00XX escapes, 2-space indent, pure ASCII."""
    return json.dumps(_meta_encode(obj), ensure_ascii=True, indent=2).encode("ascii")


def _classic_record(username: str, ts: int | None) -> dict:
    return {"title": "", "media_list_data": [],
            "string_list_data": [{"href": f"https://www.instagram.com/{username}", "value": username,
                                  "timestamp": int(ts or 0)}]}


def _title_record(username: str, ts: int | None) -> dict:
    """Following entries since 2024: username only in title, '/_u/' link, no value."""
    return {"title": username,
            "string_list_data": [{"href": f"https://www.instagram.com/_u/{username}", "timestamp": int(ts or 0)}]}


def _personal_information(owner_username: str) -> dict:
    return {"profile_user": [{"media_map_data": {},
                              "string_map_data": {"Username": {"href": "", "value": owner_username,
                                                               "timestamp": 0}}}]}


def _current_files(owner: str, followers: list, following: list, pending: list, unfollowed: list) -> dict:
    base = "connections/followers_and_following/"
    size = max(1, int(_FOLLOWERS_PER_FILE))
    chunks = [followers[i:i + size] for i in range(0, len(followers), size)] or [[]]
    files: dict[str, bytes] = {}
    for number, chunk in enumerate(chunks, start=1):
        files[f"{base}followers_{number}.json"] = _meta_json([_classic_record(u, ts) for u, ts in chunk])
    files[f"{base}following.json"] = _meta_json(
        {"relationships_following": [_title_record(u, ts) for u, ts in following]})
    if pending:
        files[f"{base}pending_follow_requests.json"] = _meta_json(
            {"relationships_follow_requests_sent": [_classic_record(u, ts) for u, ts in pending]})
    if unfollowed:
        files[f"{base}recently_unfollowed_profiles.json"] = _meta_json(
            {"relationships_unfollowed_users": [_classic_record(u, ts) for u, ts in unfollowed]})
    files["personal_information/personal_information/personal_information.json"] = _meta_json(
        _personal_information(owner))
    files["start_here.html"] = _START_HERE_HTML.encode("utf-8")
    return files


def _legacy_files(owner: str, followers: list, following: list, pending: list, unfollowed: list) -> dict:
    base = "followers_and_following/"
    files = {
        f"{base}followers.json": _meta_json(
            {"relationships_followers": [_classic_record(u, ts) for u, ts in followers]}),
        f"{base}following.json": _meta_json(
            {"relationships_following": [_classic_record(u, ts) for u, ts in following]}),
    }
    if pending:
        files[f"{base}pending_follow_requests.json"] = _meta_json(
            {"relationships_follow_requests_sent": [_classic_record(u, ts) for u, ts in pending]})
    if unfollowed:
        files[f"{base}recently_unfollowed_accounts.json"] = _meta_json(
            {"relationships_unfollowed_users": [_classic_record(u, ts) for u, ts in unfollowed]})
    files["account_information/personal_information.json"] = _meta_json(_personal_information(owner))
    return files


def write_export_zip(*, owner_username: str, followers: Iterable[tuple[str, int]],
                     following: Iterable[tuple[str, int]], pending_sent: Iterable[tuple[str, int]] = (),
                     recently_unfollowed: Iterable[tuple[str, int]] = (), legacy_format: bool = False) -> bytes:
    """An export ZIP like Meta's (2025-2026 layout, or the 2021 one with legacy_format=True).

    Lists are (username, unix timestamp) pairs, written in the given order (Instagram
    lists the most recent first). Empty optional lists produce no file, like Meta.
    """
    build = _legacy_files if legacy_format else _current_files
    files = build(owner_username, list(followers), list(following), list(pending_sent), list(recently_unfollowed))
    now = util.utcnow()
    stamp = (max(1980, now.year), now.month, now.day, now.hour, now.minute, now.second)
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        for path, content in files.items():
            info = zipfile.ZipInfo(path, date_time=stamp)
            info.compress_type = zipfile.ZIP_DEFLATED
            info.external_attr = 0o644 << 16
            zf.writestr(info, content)
    return buffer.getvalue()
