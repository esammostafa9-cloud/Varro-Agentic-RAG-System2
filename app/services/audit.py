"""The audit log: who did what, for admins.

Records ids, names and field names only. Never document text, questions, answers, passwords
or keys; `detail` is checked against a short list of allowed keys so a careless call can't
write one.
"""

import json
import logging

from app import db

logger = logging.getLogger(__name__)

PAGE_MAX = 200
_DETAIL_KEYS = frozenset(
    {
        "name",
        "email",
        "role",
        "active",
        "fields",
        "provider",
        "model",
        "filename",
        "workspace",
        "user",
        "count",
        "status",
        "tool",
        "reason",
        "kind",
    }
)
_DETAIL_VALUE_MAX = 300


def _clean(detail: dict | None) -> str:
    out = {}
    for key, value in (detail or {}).items():
        if key not in _DETAIL_KEYS:
            continue
        if isinstance(value, bool | int | float) or value is None:
            out[key] = value
        elif isinstance(value, list | tuple):
            out[key] = [str(v)[:_DETAIL_VALUE_MAX] for v in value][:50]
        else:
            out[key] = str(value)[:_DETAIL_VALUE_MAX]
    return json.dumps(out, ensure_ascii=False)


def record(
    action: str,
    *,
    user_id: str | None,
    target_type: str | None = None,
    target_id: str | None = None,
    detail: dict | None = None,
) -> None:
    """Add an entry. A failure here is logged, never raised: it must not undo the action."""
    try:
        with db.connect() as conn:
            conn.execute(
                "INSERT INTO audit_log (at, user_id, action, target_type, target_id, detail) "
                "VALUES (?, ?, ?, ?, ?, ?)",
                (db.now(), user_id, action, target_type, target_id, _clean(detail)),
            )
    except Exception as exc:
        logger.error("Could not write the audit log (%s, %s)", action, type(exc).__name__)


def entries(*, limit: int = 100, before: int | None = None, action: str | None = None) -> list[dict]:
    """Newest first. `before` pages back by entry id."""
    where, params = [], []
    if before is not None:
        where.append("a.id < ?")
        params.append(before)
    if action:
        where.append("a.action LIKE ?")
        params.append(f"{action}%")
    sql = (
        "SELECT a.id, a.at, a.action, a.target_type, a.target_id, a.detail, a.user_id, u.name AS user_name "
        "FROM audit_log a LEFT JOIN users u ON u.id = a.user_id"
    )
    if where:
        sql += " WHERE " + " AND ".join(where)
    sql += " ORDER BY a.id DESC LIMIT ?"
    params.append(max(1, min(limit, PAGE_MAX)))
    with db.connect() as conn:
        rows = conn.execute(sql, params).fetchall()
    out = []
    for r in rows:
        d = dict(r)
        try:
            d["detail"] = json.loads(d["detail"] or "{}")
        except ValueError:
            d["detail"] = {}
        out.append(d)
    return out
