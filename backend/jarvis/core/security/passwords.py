from argon2 import PasswordHasher
from argon2.exceptions import Argon2Error, InvalidHashError

_hasher = PasswordHasher()
# Checked when the login does not exist, so both cases take the same time.
_DUMMY = _hasher.hash("no such user")


def hash_password(password: str) -> str:
    return _hasher.hash(password)


def verify_password(stored: str | None, password: str) -> bool:
    try:
        _hasher.verify(stored or _DUMMY, password)
    except (Argon2Error, InvalidHashError):
        return False
    return stored is not None
