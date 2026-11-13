"""Encryption for secrets stored in the app database, such as API keys pasted in Settings.

The master key comes from SECRET_KEY when it is set. Otherwise one is generated on first use and
kept in DATA_DIR/secret.key, outside the database. That protects a copied database or a leaked
backup; it cannot protect against someone who controls this computer, who can read both files.
"""

import base64
import contextlib
import hashlib
import logging
import os
import threading
from functools import lru_cache
from pathlib import Path

from cryptography.fernet import Fernet, InvalidToken

from app.config import settings

logger = logging.getLogger(__name__)

KEY_FILE = "secret.key"
# From the app's earlier name (Sentinel): changing it would make every saved API key unreadable.
_SALT = b"sentinel-rag/secret-key/v1"
_lock = threading.Lock()
_warned = False


def _key_path() -> Path:
    settings.data_dir.mkdir(parents=True, exist_ok=True)
    return settings.data_dir / KEY_FILE


def _load_or_create_key() -> bytes:
    if settings.secret_key is not None:
        # Stretched with scrypt, so a stolen database can't be tried against guesses quickly.
        digest = hashlib.scrypt(
            settings.secret_key.get_secret_value().encode(), salt=_SALT, n=2**14, r=8, p=1, dklen=32
        )
        return base64.urlsafe_b64encode(digest)
    path = _key_path()
    with _lock:
        if not path.exists():
            _create_key_file(path)
        key = path.read_bytes().strip()
    try:
        Fernet(key)
    except ValueError:
        raise RuntimeError(
            f"{path} is not a valid key. Restore it from a backup,"
            " or remove it and enter saved API keys again."
        ) from None
    return key


def _create_key_file(path: Path) -> None:
    """Write a new key to a temporary file, then link it into place, so the key file is never
    seen half-written, and two processes starting together end up with the same key."""
    tmp = path.with_name(f"{path.name}.{os.getpid()}.{threading.get_ident()}.tmp")
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    try:
        with os.fdopen(fd, "wb") as f:
            f.write(Fernet.generate_key())
            f.flush()
            os.fsync(f.fileno())
        with contextlib.suppress(FileExistsError):  # another process won the race; its key is used
            os.link(tmp, path)
    finally:
        tmp.unlink(missing_ok=True)


@lru_cache(maxsize=1)
def _fernet() -> Fernet:
    return Fernet(_load_or_create_key())


def reset() -> None:
    """Forget the cached key (tests point the app at a new data folder)."""
    global _warned
    _fernet.cache_clear()
    _warned = False


def encrypt(secret: str) -> str:
    return _fernet().encrypt(secret.encode()).decode()


def decrypt(token: str) -> str | None:
    """The secret, or None when it can't be read (the key changed, or the value was altered)."""
    global _warned
    try:
        return _fernet().decrypt(token.encode()).decode()
    except (InvalidToken, ValueError):
        if not _warned:  # once per process: the model list is read every 30 seconds
            _warned = True
            logger.error("A stored secret could not be decrypted; it must be entered again")
        return None


def hint(secret: str) -> str:
    """Enough of a key to recognise it, never enough to use it."""
    return f"…{secret[-4:]}" if len(secret) >= 12 else "…"
