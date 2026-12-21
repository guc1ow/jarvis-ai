"""Create the single owner account, or change its password with --reset."""

import getpass
import sys

import psycopg

from jarvis.core.security.passwords import hash_password
from jarvis.database import conninfo

MIN_LENGTH = 12


def main() -> int:
    reset = "--reset" in sys.argv
    with psycopg.connect(conninfo()) as conn:
        owner = conn.execute("SELECT id, login FROM users WHERE role = 'owner'").fetchone()
        if owner and not reset:
            print("Owner account already exists.")
            return 0
        if reset and not owner:
            print("There is no owner account yet. Run without --reset.")
            return 1
        login = owner[1] if owner else input("Login: ").strip()
        password = getpass.getpass(f"Password for {login} (at least {MIN_LENGTH} characters): ")
        if not login or len(password) < MIN_LENGTH:
            print("Login is empty or the password is too short.")
            return 1
        if password != getpass.getpass("Repeat password: "):
            print("Passwords do not match.")
            return 1
        if owner:
            conn.execute("UPDATE users SET password_hash = %s WHERE id = %s", (hash_password(password), owner[0]))
            conn.execute(
                "UPDATE auth_sessions SET revoked_at = now() WHERE user_id = %s AND revoked_at IS NULL",
                (owner[0],),
            )
            conn.execute("INSERT INTO audit_log (actor, action, decision) VALUES ('system', 'owner.reset', 'executed')")
        else:
            conn.execute(
                "INSERT INTO users (login, password_hash, role) VALUES (%s, %s, 'owner')",
                (login, hash_password(password)),
            )
            conn.execute(
                "INSERT INTO audit_log (actor, action, decision) VALUES ('system', 'owner.create', 'executed')"
            )
    print("Saved.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
