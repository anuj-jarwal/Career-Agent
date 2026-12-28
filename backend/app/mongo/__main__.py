"""The commands behind mongodb.cmd: python -m app.mongo connect | status | sync | check | restore"""

from __future__ import annotations

import getpass
import sys

from pymongo.errors import PyMongoError

from ..config import ENV_FILE, get_settings
from ..db import init_db
from .connection import MongoProblem, check_uri, explain, hosts, open_client
from .mirror import mirror, prepare, waiting
from .restore import restore


def _save(name: str, value: str) -> None:
    """Set one line of the .env file and leave the others as they are."""
    lines = ENV_FILE.read_text(encoding="utf-8-sig").splitlines() if ENV_FILE.exists() else []
    places = [i for i, x in enumerate(lines) if x.split("=", 1)[0].strip().upper() == name]
    new = f"{name}='{value}'"
    if places:
        lines = [new if i == places[0] else x for i, x in enumerate(lines) if i not in places[1:]]
    else:
        lines.append(new)
    temporary = ENV_FILE.with_name(".env.tmp")  # git ignores this name too
    temporary.touch(mode=0o600)
    temporary.write_text("\n".join(lines) + "\n", encoding="utf-8", newline="\n")
    temporary.replace(ENV_FILE)


def connect() -> None:
    if sys.stdin.isatty():
        print("In Atlas, choose Connect, then Drivers, and copy the connection string.")
        print("Put your database user's password in it, then paste it here. Right-click to paste. It stays hidden.")
        uri = getpass.getpass("Connection string: ")
    else:
        uri = sys.stdin.readline()
    uri = check_uri(uri)
    if "'" in uri or "\\" in uri:
        raise MongoProblem("Write special characters in the password percent-encoded, for example ' as %27.")
    print("Connecting...")
    open_client(uri).close()
    _save("MONGODB_URI", uri)
    print(f"Connected to {', '.join(hosts(uri))}. The connection string is saved in {ENV_FILE}.")
    print("Restart Career Agent, and it copies your data to MongoDB by itself.")


def _need() -> None:
    if not get_settings().mongodb_uri:
        raise MongoProblem("MongoDB is not set up yet. Run this with: connect")


def _open() -> None:
    _need()
    init_db()
    prepare(True)
    mirror.connect()


def sync() -> None:
    _open()
    while mirror.push():
        pass
    print("Every change is in MongoDB.")


def status() -> None:
    _open()
    s = mirror.status()
    print(f"Connected to {s['host']}, database {s['database']}. Changes waiting: {waiting()}.")
    for name in sorted(mirror.db.list_collection_names()):
        print(f"  {name:20} {mirror.db[name].estimated_document_count()}")


def check() -> None:
    _open()
    result = mirror.compare()
    for c in result:
        print(f"  {c['name']:20} here {c['here']:>6}   MongoDB {c['there']:>6}   different {c['different']}")
    wrong = sum(c["different"] for c in result)
    print("Both sides are identical." if not wrong else f"{wrong} records differ. Run this with: sync")


def bring_back() -> None:
    _need()
    init_db()
    for name, n in restore().items():
        print(f"  {name:20} {n}")
    print("Restored. Sign in with your usual password, then add your keys again in Settings: they are never copied.")


COMMANDS = {"connect": connect, "status": status, "sync": sync, "check": check, "restore": bring_back}


def main(argv: list[str]) -> int:
    if len(argv) != 1 or argv[0] not in COMMANDS:
        print(f"Choose one of: {', '.join(COMMANDS)}")
        return 2
    try:
        COMMANDS[argv[0]]()
        return 0
    except (MongoProblem, PyMongoError, OSError, ValueError) as exc:
        print(explain(exc))
        return 1
    finally:
        mirror.close()


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
