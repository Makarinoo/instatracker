"""Comparison of two tracked profiles: common followers / followings and who follows whom (SPEC §7.3)."""
from __future__ import annotations

import importlib
import sqlite3
from dataclasses import dataclass
from types import ModuleType

from . import accounts, diff, util
from .errors import NotFoundLocal, UserError


@dataclass
class _Side:
    pk: str
    account: sqlite3.Row
    scan: sqlite3.Row
    followers: dict[str, sqlite3.Row]      # pk -> accounts row
    following: dict[str, sqlite3.Row]


def compare_targets(conn: sqlite3.Connection, pk_a: str, pk_b: str) -> dict:
    """Venn counts, common lists and relationship of two targets, from their display scans."""
    pk_a, pk_b = str(pk_a), str(pk_b)
    if pk_a == pk_b:
        raise UserError("Choisis deux profils différents à comparer.")
    a = _load_side(conn, pk_a)
    b = _load_side(conn, pk_b)
    return {
        "a": accounts.account_ref(a.account),
        "b": accounts.account_ref(b.account),
        "scans": {"a": _scan_summary(a.scan), "b": _scan_summary(b.scan)},
        "relation": {"a_follows_b": _follows(a, b), "b_follows_a": _follows(b, a)},
        "followers": _venn(a.followers, b.followers),
        "following": _venn(a.following, b.following),
        "common_followers": _sorted_refs(a.followers, a.followers.keys() & b.followers.keys()),
        "common_following": _sorted_refs(a.following, a.following.keys() & b.following.keys()),
    }


def _load_side(conn: sqlite3.Connection, pk: str) -> _Side:
    account = accounts.get_account(conn, pk)
    if accounts.get_target(conn, pk) is None or account is None:
        raise NotFoundLocal("Ce profil n'est pas suivi dans InstaTracker.")
    scan_id = _display_scan_id(conn, pk)
    if scan_id is None:
        raise UserError(f"@{account['username']} n'a pas encore été scanné : lance un scan avant de comparer.")
    return _Side(pk, account, diff.get_scan(conn, scan_id),
                 _edge_accounts(conn, scan_id, "followers"), _edge_accounts(conn, scan_id, "following"))


def _edge_accounts(conn: sqlite3.Connection, scan_id: int, list_name: str) -> dict[str, sqlite3.Row]:
    rows = conn.execute(
        """SELECT a.* FROM scan_edges e JOIN accounts a ON a.pk = e.account_pk
           WHERE e.scan_id = ? AND e.list = ?""",
        (int(scan_id), list_name),
    )
    return {r["pk"]: r for r in rows}


def _follows(src: _Side, dst: _Side) -> bool | None:
    """src follows dst? Seen in either list -> True; absent from a complete list -> False; else unknown."""
    if dst.pk in src.following or src.pk in dst.followers:
        return True
    if src.scan["following_complete"] or dst.scan["followers_complete"]:
        return False
    return None


def _venn(a: dict, b: dict) -> dict:
    return {"only_a": len(a.keys() - b.keys()), "common": len(a.keys() & b.keys()), "only_b": len(b.keys() - a.keys())}


def _sorted_refs(rows: dict[str, sqlite3.Row], pks) -> list[dict]:
    selected = sorted((rows[pk] for pk in pks), key=lambda r: (r["username"].casefold(), r["pk"]))
    return [accounts.account_ref(r) for r in selected]


# --------------------------------------------------------------------------- #
# Display scan and ScanSummary: delegated to insights.py (single source of
# truth for the dashboard) with a local fallback that follows SPEC §3 / §9.2.
# --------------------------------------------------------------------------- #
def _insights() -> ModuleType | None:
    try:
        return importlib.import_module(f"{__package__}.insights")
    except ImportError:
        return None


def _display_scan_id(conn: sqlite3.Connection, pk: str) -> int | None:
    module = _insights()
    if module is not None and hasattr(module, "display_scan_id"):
        return module.display_scan_id(conn, pk)
    baseline = diff.latest_baseline(conn, pk)
    if baseline is not None:
        return baseline
    row = conn.execute(
        "SELECT id FROM scans WHERE target_pk = ? AND status = 'incomplete' ORDER BY id DESC LIMIT 1", (pk,)
    ).fetchone()
    return row["id"] if row else None


def _scan_summary(row: sqlite3.Row) -> dict:
    module = _insights()
    if module is not None and hasattr(module, "scan_summary"):
        return module.scan_summary(row)
    return {
        "id": row["id"], "target_pk": row["target_pk"], "status": row["status"], "trigger": row["trigger"],
        "started_at": row["started_at"], "finished_at": row["finished_at"],
        "followers_expected": row["followers_expected"], "following_expected": row["following_expected"],
        "followers_fetched": row["followers_fetched"], "following_fetched": row["following_fetched"],
        "followers_complete": bool(row["followers_complete"]), "following_complete": bool(row["following_complete"]),
        "forced": bool(row["forced"]), "suspicious": bool(row["suspicious"]), "is_baseline": diff.is_baseline(row),
        "prev_scan_id": row["prev_scan_id"], "summary": util.json_loads(row["summary_json"]),
        "error_kind": row["error_kind"], "error": row["error"],
    }
