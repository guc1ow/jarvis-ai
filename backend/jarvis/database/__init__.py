import os
from pathlib import Path

from psycopg.conninfo import make_conninfo


def conninfo() -> str:
    """Connection settings from the environment. The password comes from a secret file."""
    return make_conninfo(
        host=os.environ["DB_HOST"],
        port=os.environ.get("DB_PORT", "5432"),
        dbname=os.environ.get("DB_NAME", "jarvis"),
        user=os.environ["DB_USER"],
        password=Path(os.environ["DB_PASSWORD_FILE"]).read_text().strip(),
        connect_timeout=5,
    )
