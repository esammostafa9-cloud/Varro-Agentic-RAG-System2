"""People, passwords and sessions.

Passwords are hashed with scrypt (standard library, salted, memory-hard) and re-hashed on sign-in
when the cost changes. A session is a random token in an HttpOnly cookie; only its SHA-256 is
stored, so a copy of the database can't be used to sign in. Failed sign-ins lock an email for
one address after a few tries, and for everyone after many; the route adds a per-IP limit.
A password set by an admin (a first password, or a reset) must be changed at the next sign-in.
"""

import base64
import hashlib
import hmac
import json
import re
import secrets
import threading
import time
from collections import OrderedDict
from datetime import UTC, datetime, timedelta

from app import db
from app.errors import ConflictError, NotFoundError, ValidationError

ROLES = ("admin", "member")
PASSWORD_MIN = 10
PASSWORD_MAX = 200
SESSION_IDLE = timedelta(days=14)
SESSION_MAX = timedelta(days=90)
_SEEN_EVERY = timedelta(minutes=10)  # how often a session's last-seen time is written
_EMAIL = re.compile(r"^[^@\s]{1,64}@[^@\s]{1,190}\.[^@\s]{2,63}$")

# scrypt cost: 32 MiB and roughly 100 ms per hash on a laptop.
_N, _R, _P = 2**15, 8, 1
_MAXMEM = 64 * 1024 * 1024
_DUMMY_HASH: str | None = None  # checked against unknown emails, so they take as long as known ones

# Failed sign-ins in the last _LOCK_WINDOW seconds: an email is locked for one address after
# _LOCK_PAIR failures from it, and for everyone after _LOCK_EMAIL (a slow spread-out attack).
# Keyed by both, so a stranger can't lock someone out just by typing their email a few times.
_LOCK_PAIR = 8
_LOCK_EMAIL = 40
_LOCK_WINDOW = 15 * 60
_MAX_TRACKED = 10_000
_failures: "OrderedDict[str, list[float]]" = OrderedDict()
_failures_lock = threading.Lock()

_setup_code: str | None = None


class SignInError(ValidationError):
    """Wrong email or password, or a deactivated account. One message for all of them."""

    status_code = 401


# ---------- Passwords ----------


def hash_password(password: str) -> str:
    salt = secrets.token_bytes(16)
    digest = hashlib.scrypt(password.encode(), salt=salt, n=_N, r=_R, p=_P, maxmem=_MAXMEM, dklen=32)
    encode = base64.b64encode
    return f"scrypt${_N}${_R}${_P}${encode(salt).decode()}${encode(digest).decode()}"


def verify_password(password: str, stored: str) -> bool:
    try:
        scheme, n, r, p, salt, digest = stored.split("$")
        if scheme != "scrypt" or int(n) > 2**17 or int(r) > 16 or int(p) > 4:
            return False
        expected = base64.b64decode(digest)
        actual = hashlib.scrypt(
            password.encode(),
            salt=base64.b64decode(salt),
            n=int(n),
            r=int(r),
            p=int(p),
            maxmem=_MAXMEM * 4,
            dklen=len(expected),
        )
    except (ValueError, TypeError):
        return False
    return hmac.compare_digest(actual, expected)


def _needs_rehash(stored: str) -> bool:
    return not stored.startswith(f"scrypt${_N}${_R}${_P}$")


def check_password(password: str, email: str = "") -> None:
    if len(password) < PASSWORD_MIN:
        raise ValidationError(f"Use a password of at least {PASSWORD_MIN} characters.")
    if len(password) > PASSWORD_MAX:
        raise ValidationError(f"Use a password of at most {PASSWORD_MAX} characters.")
    if email and password.strip().lower() == email.strip().lower():
        raise ValidationError("The password can't be the email address.")


def normalize_email(email: str) -> str:
    email = email.strip().lower()
    if len(email) > 254 or not _EMAIL.match(email):
        raise ValidationError("Enter a valid email address.")
    return email


# ---------- The first admin ----------


def setup_code() -> str:
    """A one-time code for the setup screen, shown in the server's console when team mode starts
    with no accounts. Whoever reaches the setup screen first can't become admin without it."""
    global _setup_code
    if _setup_code is None:
        _setup_code = "-".join(secrets.token_hex(3) for _ in range(3))
    return _setup_code


def reset_setup_code() -> None:
    global _setup_code
    _setup_code = None


# ---------- People ----------

_USER_FIELDS = "id, email, name, role, active, created_at, last_login_at, must_change_password"


def _user(row) -> dict:
    d = dict(row)
    d["active"] = bool(d["active"])
    d["must_change_password"] = bool(d.get("must_change_password"))
    return d


# Without team mode the app is used as this one account, an admin nobody signs in to. It can't
# sign in (its password hash is not a hash) and its address can't be typed (no dot after the @).
# It is never listed, counted as an admin, offered as an assignee or changed by an admin.
LOCAL_OWNER_EMAIL = "owner@localhost"
# Nobody may take the agent's name (tasks.AGENT_NAME), nor its name from before the app was
# renamed, which old tasks still carry until the next start migrates them (db._migrate).
AGENT_NAMES = frozenset({"varro agent", "sentinel agent"})
_NO_PASSWORD = "!"  # noqa: S105 - deliberately not a valid hash: nobody can sign in with it


def count_users() -> int:
    """Real accounts: the local owner of a single-person app doesn't count."""
    with db.connect() as conn:
        return conn.execute("SELECT COUNT(*) FROM users WHERE email != ?", (LOCAL_OWNER_EMAIL,)).fetchone()[0]


def setup_required() -> bool:
    return count_users() == 0


def local_owner() -> dict:
    """The account a single-person app runs as, made on first use. Takes over conversations
    made before accounts existed."""
    with db.connect() as conn:
        row = conn.execute(
            f"SELECT {_USER_FIELDS} FROM users WHERE email = ?",  # noqa: S608 - a constant column list
            (LOCAL_OWNER_EMAIL,),
        ).fetchone()
        if row is not None:
            return _user(row)
        conn.execute("BEGIN IMMEDIATE")
        row = conn.execute("SELECT id FROM users WHERE email = ?", (LOCAL_OWNER_EMAIL,)).fetchone()
        if row is None:
            user_id = db.new_id()
            conn.execute(
                "INSERT INTO users (id, email, name, role, password_hash, active, created_at) "
                "VALUES (?, ?, 'You', 'admin', ?, 1, ?)",
                (user_id, LOCAL_OWNER_EMAIL, _NO_PASSWORD, db.now()),
            )
            conn.execute("UPDATE conversations SET user_id = ? WHERE user_id IS NULL", (user_id,))
    with db.connect() as conn:
        row = conn.execute(
            f"SELECT {_USER_FIELDS} FROM users WHERE email = ?",  # noqa: S608 - a constant column list
            (LOCAL_OWNER_EMAIL,),
        ).fetchone()
    return _user(row)


def list_users() -> list[dict]:
    with db.connect() as conn:
        rows = conn.execute(
            f"SELECT {_USER_FIELDS} FROM users WHERE email != ? AND deleted_at IS NULL "  # noqa: S608
            "ORDER BY name COLLATE NOCASE",
            (LOCAL_OWNER_EMAIL,),
        ).fetchall()
    return [_user(r) for r in rows]


def get_user(user_id: str) -> dict:
    with db.connect() as conn:
        row = conn.execute(f"SELECT {_USER_FIELDS} FROM users WHERE id = ?", (user_id,)).fetchone()  # noqa: S608
    if row is None:
        raise NotFoundError("Person not found")
    return _user(row)


# ---------- Each person's own choices ----------

PREFERENCE_KEYS = frozenset({"provider"})  # the model provider that answers them


def preferences(user_id: str) -> dict:
    with db.connect() as conn:
        row = conn.execute("SELECT preferences FROM users WHERE id = ?", (user_id,)).fetchone()
    try:
        prefs = json.loads(row["preferences"]) if row else {}
    except ValueError:
        prefs = {}
    return {k: v for k, v in prefs.items() if k in PREFERENCE_KEYS} if isinstance(prefs, dict) else {}


def set_preference(user_id: str, key: str, value: str | None) -> dict:
    """Set (or with None, clear) one of PREFERENCE_KEYS; returns them all."""
    if key not in PREFERENCE_KEYS:
        raise ValueError(key)
    with db.connect() as conn:
        conn.execute("BEGIN IMMEDIATE")
        row = conn.execute("SELECT preferences FROM users WHERE id = ?", (user_id,)).fetchone()
        if row is None:
            raise NotFoundError("Person not found")
        try:
            prefs = json.loads(row["preferences"])
        except ValueError:
            prefs = {}
        prefs = {k: v for k, v in (prefs if isinstance(prefs, dict) else {}).items() if k in PREFERENCE_KEYS}
        if value is None:
            prefs.pop(key, None)
        else:
            prefs[key] = value
        conn.execute("UPDATE users SET preferences = ? WHERE id = ?", (json.dumps(prefs), user_id))
    return prefs


def _real_person(user_id: str) -> dict:
    """A person an admin may manage: never the hidden local owner, nor someone deleted."""
    user = get_user(user_id)
    with db.connect() as conn:
        deleted = conn.execute("SELECT deleted_at FROM users WHERE id = ?", (user_id,)).fetchone()[
            "deleted_at"
        ]
    if user["email"] == LOCAL_OWNER_EMAIL or deleted:
        raise NotFoundError("Person not found")
    return user


def _check_name_free(name: str, except_id: str | None = None) -> None:
    """Names pick people (the agent assigns by name), so two people can't share one."""
    wanted = " ".join(name.split()).casefold()
    if wanted in AGENT_NAMES:
        raise ConflictError("That name is the agent's. Choose another.")
    with db.connect() as conn:
        rows = conn.execute("SELECT id, name FROM users WHERE id != ?", (except_id or "",)).fetchall()
    if any(" ".join(r["name"].split()).casefold() == wanted for r in rows):
        raise ConflictError("Someone already has that name. Add a surname or an initial.")


def create_user(email: str, name: str, password: str, role: str) -> dict:
    """A new account with a first password chosen by an admin, to be changed at first sign-in."""
    email = normalize_email(email)
    check_password(password, email)
    if role not in ROLES:
        raise ValidationError("Unknown role")
    _check_name_free(name)
    user_id = db.new_id()
    try:
        with db.connect() as conn:
            conn.execute(
                "INSERT INTO users (id, email, name, role, password_hash, active, created_at, "
                "must_change_password) "
                "VALUES (?, ?, ?, ?, ?, 1, ?, 1)",
                (user_id, email, name, role, hash_password(password), db.now()),
            )
    except db.sqlite3.IntegrityError:
        raise ConflictError("Someone with that email address already has an account.") from None
    return get_user(user_id)


def create_first_admin(email: str, name: str, password: str, code: str) -> dict:
    """The first account, made on the setup screen when team mode is turned on. Needs the setup
    code from the server's console, and is refused once anyone has an account. A single-person
    app's owner becomes this admin, so their conversations stay theirs; otherwise it takes over
    conversations from before accounts."""
    if not hmac.compare_digest(code.strip().lower().encode(), setup_code().encode()):
        raise ValidationError("That setup code is wrong. It is shown in the server's console.")
    email = normalize_email(email)
    check_password(password, email)
    with db.connect() as conn:
        conn.execute("BEGIN IMMEDIATE")  # two setup screens submitted together: one wins
        taken = conn.execute("SELECT COUNT(*) FROM users WHERE email != ?", (LOCAL_OWNER_EMAIL,)).fetchone()[
            0
        ]
        if taken:
            raise ConflictError("Setup is already done. Sign in instead.")
        owner = conn.execute("SELECT id FROM users WHERE email = ?", (LOCAL_OWNER_EMAIL,)).fetchone()
        if owner is not None:
            user_id = owner["id"]
            conn.execute(
                "UPDATE users SET email = ?, name = ?, password_hash = ?, role = 'admin', active = 1, "
                "must_change_password = 0 WHERE id = ?",
                (email, name, hash_password(password), user_id),
            )
        else:
            user_id = db.new_id()
            conn.execute(
                "INSERT INTO users (id, email, name, role, password_hash, active, created_at) "
                "VALUES (?, ?, ?, 'admin', ?, 1, ?)",
                (user_id, email, name, hash_password(password), db.now()),
            )
        conn.execute("UPDATE conversations SET user_id = ? WHERE user_id IS NULL", (user_id,))
        conn.execute("UPDATE users SET last_login_at = ? WHERE id = ?", (db.now(), user_id))  # signed in now
    reset_setup_code()
    return get_user(user_id)


def _active_admins(conn) -> int:
    return conn.execute(
        "SELECT COUNT(*) FROM users WHERE role = 'admin' AND active = 1 AND email != ?", (LOCAL_OWNER_EMAIL,)
    ).fetchone()[0]


def update_user(user_id: str, changes: dict, *, acting_user_id: str) -> dict:
    """Change a person's name, role, active state or password. Keeps at least one active admin,
    and nobody can deactivate or demote themselves (an admin locking themselves out). A reset
    password must be changed at the next sign-in."""
    target = _real_person(user_id)
    fields: dict = {}
    if "name" in changes:
        _check_name_free(changes["name"], except_id=user_id)
        fields["name"] = changes["name"]
    if "role" in changes:
        if changes["role"] not in ROLES:
            raise ValidationError("Unknown role")
        fields["role"] = changes["role"]
    if "active" in changes:
        fields["active"] = 1 if changes["active"] else 0
    if changes.get("password"):
        check_password(changes["password"], target["email"])
        fields["password_hash"] = hash_password(changes["password"])
        fields["must_change_password"] = 1
    if not fields:
        return target
    with db.connect() as conn:
        conn.execute("BEGIN IMMEDIATE")
        # Checked again under the write lock: the acting admin may have been demoted meanwhile.
        actor = conn.execute("SELECT role, active FROM users WHERE id = ?", (acting_user_id,)).fetchone()
        if actor is None or actor["role"] != "admin" or not actor["active"]:
            raise ValidationError("Only an admin can do this.")
        if user_id == acting_user_id and (fields.get("role") == "member" or fields.get("active") == 0):
            raise ValidationError("You can't remove your own admin access. Ask another admin.")
        # Deleted by another admin a moment ago: it must stay deleted (no password, no sign-in).
        if conn.execute("SELECT deleted_at FROM users WHERE id = ?", (user_id,)).fetchone()["deleted_at"]:
            raise NotFoundError("Person not found")
        assignments = ", ".join(f"{k} = ?" for k in fields)
        conn.execute(f"UPDATE users SET {assignments} WHERE id = ?", (*fields.values(), user_id))  # noqa: S608
        if _active_admins(conn) == 0:
            raise ValidationError("There must be at least one active admin.")
        if fields.get("active") == 0 or "password_hash" in fields or fields.get("role") == "member":
            # Signed out everywhere: a deactivated person, or a reset password, ends old sessions.
            conn.execute("DELETE FROM sessions WHERE user_id = ?", (user_id,))
    return get_user(user_id)


def change_own_password(user_id: str, current: str, new: str, keep_token_hash: str | None) -> None:
    with db.connect() as conn:
        row = conn.execute("SELECT email, password_hash FROM users WHERE id = ?", (user_id,)).fetchone()
    if row is None or not verify_password(current, row["password_hash"]):
        raise ValidationError("The current password is wrong.")
    check_password(new, row["email"])
    if hmac.compare_digest(current.encode(), new.encode()):
        raise ValidationError("Choose a password different from the current one.")
    new_hash = hash_password(new)
    with db.connect() as conn:
        conn.execute("BEGIN IMMEDIATE")
        # Still the same password? Another browser may have changed it a moment ago.
        latest = conn.execute("SELECT password_hash FROM users WHERE id = ?", (user_id,)).fetchone()
        if latest is None or latest["password_hash"] != row["password_hash"]:
            raise ValidationError("Your password was just changed elsewhere. Sign in again.")
        conn.execute(
            "UPDATE users SET password_hash = ?, must_change_password = 0 WHERE id = ?", (new_hash, user_id)
        )
        # Other browsers signed in with the old password are signed out; this one stays.
        conn.execute(
            "DELETE FROM sessions WHERE user_id = ? AND token_hash != ?", (user_id, keep_token_hash or "")
        )


# ---------- A person's own data: export and deletion ----------

EXPORT_FORMAT = "varro-account-export/1"


def _loads(text: str | None, default):
    try:
        value = json.loads(text) if text else default
    except ValueError:
        return default
    return value if isinstance(value, type(default)) else default


def export_person(user_id: str, *, open_only: bool = True) -> dict:
    """Everything the app holds about one person, as plain JSON: their account, the workspaces
    they can open, their own conversations, the tasks given to them or made or approved by
    them, their comments, the questions they sent to managers, what they were told and what
    they did. Workspace documents are the workspace's, so only the passages their answers cited
    are included, as shown to them.

    A person downloading their own data gets what is in the workspaces they can open now: one
    they were removed from is no longer theirs to read. An admin answering a request to see
    someone's data passes open_only=False and gets all of it, except that conversations are
    private: for an active person, who can download their own, only their number is given."""
    person = get_user(user_id)
    with db.connect() as conn:
        if conn.execute("SELECT deleted_at FROM users WHERE id = ?", (user_id,)).fetchone()["deleted_at"]:
            raise NotFoundError("Person not found")
        names = {r["id"]: r["name"] for r in conn.execute("SELECT id, name FROM workspaces")}
        if person["role"] == "admin":
            workspaces = [{"id": i, "name": n, "role": "admin"} for i, n in names.items()]
        else:
            workspaces = [
                {"id": r["workspace_id"], "name": names.get(r["workspace_id"], ""), "role": r["role"]}
                for r in conn.execute(
                    "SELECT workspace_id, role FROM workspace_members WHERE user_id = ? ORDER BY added_at",
                    (user_id,),
                )
            ]
        shown = {w["id"] for w in workspaces} if open_only else set(names)

        def kept(rows):
            return [r for r in rows if r["workspace_id"] in shown]

        conversations = []
        for c in kept(
            conn.execute(
                "SELECT id, workspace_id, title, created_at, updated_at FROM conversations "
                "WHERE user_id = ? ORDER BY created_at",
                (user_id,),
            ).fetchall()
        ):
            messages = [
                {
                    "role": m["role"],
                    "content": m["content"],
                    "feedback": m["feedback"],
                    "created_at": m["created_at"],
                    "sources": [
                        {k: s.get(k) for k in ("n", "filename", "page", "snippet", "cited")}
                        for s in _loads(m["sources"], [])
                        if isinstance(s, dict)
                    ],
                }
                for m in conn.execute(
                    "SELECT role, content, sources, feedback, created_at FROM messages "
                    "WHERE conversation_id = ? ORDER BY id",
                    (c["id"],),
                )
            ]
            conversations.append(
                {**dict(c), "workspace": names.get(c["workspace_id"], ""), "messages": messages}
            )
        tasks = [
            {
                **{k: t[k] for k in ("id", "title", "details", "assignee", "due_date", "status")},
                "workspace": names.get(t["workspace_id"], ""),
                "created_at": t["created_at"],
                "updated_at": t["updated_at"],
                "yours_because": [
                    why
                    for why, field in (
                        ("assigned", "assignee_id"),
                        ("created", "created_by"),
                        ("approved", "approved_by"),
                    )
                    if t[field] == user_id
                ],
            }
            for t in kept(
                conn.execute(
                    "SELECT * FROM tasks WHERE ? IN (assignee_id, created_by, approved_by) "
                    "ORDER BY created_at",
                    (user_id,),
                )
            )
        ]
        comments = [
            {k: r[k] for k in ("task_id", "task_title", "body", "at")}
            for r in kept(
                conn.execute(
                    "SELECT e.task_id, t.title AS task_title, t.workspace_id, e.body, e.at "
                    "FROM task_events e JOIN tasks t ON t.id = e.task_id "
                    "WHERE e.user_id = ? AND e.kind = 'comment' ORDER BY e.id",
                    (user_id,),
                )
            )
        ]
        questions = [
            {**dict(r), "workspace": names.get(r["workspace_id"], "")}
            for r in kept(
                conn.execute(
                    "SELECT workspace_id, question, created_at, resolved_at FROM info_requests "
                    "WHERE user_id = ? ORDER BY created_at",
                    (user_id,),
                )
            )
        ]
        notifications = [
            {k: r[k] for k in ("kind", "task_id", "created_at", "read_at")}
            for r in kept(
                conn.execute(
                    "SELECT workspace_id, kind, task_id, created_at, read_at FROM notifications "
                    "WHERE user_id = ? ORDER BY id",
                    (user_id,),
                )
            )
        ]
        activity = [
            dict(r)
            for r in conn.execute(
                "SELECT at, action, target_type, target_id FROM audit_log WHERE user_id = ? ORDER BY id",
                (user_id,),
            )
        ]
    return {
        "format": EXPORT_FORMAT,
        "exported_at": db.now(),
        "person": {k: person[k] for k in ("name", "email", "role", "active", "created_at", "last_login_at")}
        | {"preferences": preferences(user_id)},
        "workspaces": workspaces,
        "conversations": conversations if open_only or not person["active"] else [],
        **({"conversations_left_out": len(conversations)} if not open_only and person["active"] else {}),
        "tasks": tasks,
        "comments": comments,
        "questions_sent_to_managers": questions,
        "notifications": notifications,
        "activity": activity,
    }


def deleted_name(user_id: str) -> str:
    return f"Deleted person {user_id[:6]}"


def delete_person(user_id: str, *, acting_user_id: str) -> None:
    """Erase a deactivated person, for an admin. Their account details, conversations, questions
    to managers, notifications, sessions and access go. What the workspace needs to keep making
    sense stays, under the name "Deleted person ...": the tasks they were given or made, their
    comments on tasks, and the activity log's record of what they did. The account row stays
    too, emptied, so those records still point at someone; it can never sign in again.

    Only a deactivated person can be deleted (deactivating comes first, and is reversible), and
    nobody can delete themselves."""
    target = _real_person(user_id)
    if user_id == acting_user_id:
        raise ValidationError("You can't delete your own account. Ask another admin.")
    if target["active"]:
        raise ValidationError("Deactivate this person first. Deleting can't be undone.")
    new_name = deleted_name(user_id)
    with db.connect() as conn:
        conn.execute("BEGIN IMMEDIATE")
        actor = conn.execute("SELECT role, active FROM users WHERE id = ?", (acting_user_id,)).fetchone()
        if actor is None or actor["role"] != "admin" or not actor["active"]:
            raise ValidationError("Only an admin can do this.")
        row = conn.execute(
            "SELECT name, email, active, deleted_at FROM users WHERE id = ?", (user_id,)
        ).fetchone()
        if row is None or row["deleted_at"]:
            raise NotFoundError("Person not found")
        if row["active"]:  # reactivated a moment ago, in another tab
            raise ValidationError("Deactivate this person first. Deleting can't be undone.")
        # Their own conversations (their messages, and proposals made in them, cascade).
        conn.execute("DELETE FROM conversations WHERE user_id = ?", (user_id,))
        conn.execute("DELETE FROM info_requests WHERE user_id = ?", (user_id,))
        conn.execute("DELETE FROM notifications WHERE user_id = ?", (user_id,))
        conn.execute("DELETE FROM sessions WHERE user_id = ?", (user_id,))
        conn.execute("DELETE FROM workspace_members WHERE user_id = ?", (user_id,))
        conn.execute(
            "UPDATE tasks SET assignee = ? WHERE assignee_id = ?",
            (new_name, user_id),
        )
        # The activity log names people in its details ({"user": "Sam Member"}): renamed there too.
        # Details are stored as written (audit.record keeps non-ASCII letters), so look for that.
        gone = {row["name"], row["email"]}
        for entry in conn.execute(
            "SELECT id, detail FROM audit_log WHERE instr(detail, ?) > 0 OR instr(detail, ?) > 0",
            tuple(json.dumps(v, ensure_ascii=False)[1:-1] for v in (row["name"], row["email"])),
        ).fetchall():
            detail = _loads(entry["detail"], {})
            changed = {k: (new_name if v in gone else v) for k, v in detail.items()}
            if changed != detail:
                conn.execute(
                    "UPDATE audit_log SET detail = ? WHERE id = ?",
                    (json.dumps(changed, ensure_ascii=False), entry["id"]),
                )
        conn.execute(
            "UPDATE users SET email = ?, name = ?, role = 'member', password_hash = ?, active = 0, "
            "must_change_password = 0, last_login_at = NULL, preferences = '{}', deleted_at = ? WHERE id = ?",
            (f"deleted-{user_id}@deleted.invalid", new_name, _NO_PASSWORD, db.now(), user_id),
        )


# ---------- Signing in ----------


def _recent(key: str, now: float) -> list[float]:
    times = [t for t in _failures.get(key, []) if now - t < _LOCK_WINDOW]
    if times:
        _failures[key] = times
        _failures.move_to_end(key)
    else:
        _failures.pop(key, None)
    return times


def _locked(email: str, ip: str) -> bool:
    now = time.monotonic()
    with _failures_lock:
        return len(_recent(f"{email}|{ip}", now)) >= _LOCK_PAIR or len(_recent(email, now)) >= _LOCK_EMAIL


def _record_failure(email: str, ip: str) -> None:
    now = time.monotonic()
    with _failures_lock:
        for key in (f"{email}|{ip}", email):
            _failures.setdefault(key, []).append(now)
            _failures.move_to_end(key)
        while len(_failures) > _MAX_TRACKED:  # bounded: the least recently failed go first
            _failures.popitem(last=False)


def reset_failures() -> None:
    with _failures_lock:
        _failures.clear()


def authenticate(email: str, password: str, ip: str = "") -> dict:
    """The person with this email and password, or SignInError. Same message, and about the same
    time, whether the email exists or not."""
    global _DUMMY_HASH
    key = email.strip().lower()
    if _locked(key, ip):
        raise SignInError("Too many attempts. Wait 15 minutes, or ask an admin to reset your password.")
    with db.connect() as conn:
        row = conn.execute("SELECT id, password_hash, active FROM users WHERE email = ?", (key,)).fetchone()
    if row is None:
        if _DUMMY_HASH is None:
            _DUMMY_HASH = hash_password(secrets.token_urlsafe(16))
        verify_password(password, _DUMMY_HASH)
        _record_failure(key, ip)
        raise SignInError("Wrong email or password.")
    if not verify_password(password, row["password_hash"]) or not row["active"]:
        _record_failure(key, ip)
        raise SignInError("Wrong email or password.")
    with _failures_lock:
        _failures.pop(f"{key}|{ip}", None)
    with db.connect() as conn:
        conn.execute("UPDATE users SET last_login_at = ? WHERE id = ?", (db.now(), row["id"]))
        if _needs_rehash(row["password_hash"]):  # stronger settings since this password was set
            conn.execute(
                "UPDATE users SET password_hash = ? WHERE id = ?", (hash_password(password), row["id"])
            )
    return get_user(row["id"])


def _token_hash(token: str) -> str:
    return hashlib.sha256(token.encode()).hexdigest()


def create_session(user_id: str) -> tuple[str, str]:
    """A new session: (token for the cookie, its hash)."""
    token = secrets.token_urlsafe(32)
    now = datetime.now(UTC)
    with db.connect() as conn:
        conn.execute(
            "INSERT INTO sessions (token_hash, user_id, created_at, last_seen_at, expires_at) "
            "VALUES (?, ?, ?, ?, ?)",
            (_token_hash(token), user_id, now.isoformat(), now.isoformat(), (now + SESSION_IDLE).isoformat()),
        )
        conn.execute("DELETE FROM sessions WHERE expires_at < ?", (now.isoformat(),))
    return token, _token_hash(token)


def session_user(token: str | None) -> tuple[dict, str] | None:
    """The active person signed in with this cookie token, and the token's hash; else None.
    Keeps a session alive while it is used, up to SESSION_MAX after sign-in."""
    if not token or len(token) > 100:
        return None
    token_hash = _token_hash(token)
    now = datetime.now(UTC)
    with db.connect() as conn:
        row = conn.execute(
            "SELECT s.created_at, s.last_seen_at, s.expires_at, u.id, u.email, u.name, u.role, u.active, "
            "u.created_at AS user_created_at, u.last_login_at, u.must_change_password "
            "FROM sessions s JOIN users u ON u.id = s.user_id WHERE s.token_hash = ?",
            (token_hash,),
        ).fetchone()
        if row is None:
            return None
        if datetime.fromisoformat(row["expires_at"]) < now or not row["active"]:
            conn.execute("DELETE FROM sessions WHERE token_hash = ?", (token_hash,))
            return None
        if now - datetime.fromisoformat(row["last_seen_at"]) > _SEEN_EVERY:
            expires = min(now + SESSION_IDLE, datetime.fromisoformat(row["created_at"]) + SESSION_MAX)
            conn.execute(
                "UPDATE sessions SET last_seen_at = ?, expires_at = ? WHERE token_hash = ?",
                (now.isoformat(), expires.isoformat(), token_hash),
            )
    user = {
        "id": row["id"],
        "email": row["email"],
        "name": row["name"],
        "role": row["role"],
        "active": True,
        "created_at": row["user_created_at"],
        "last_login_at": row["last_login_at"],
        "must_change_password": bool(row["must_change_password"]),
    }
    return user, token_hash


def end_session(token: str | None) -> None:
    if token:
        with db.connect() as conn:
            conn.execute("DELETE FROM sessions WHERE token_hash = ?", (_token_hash(token),))
