"""Create a staff account for the prescription review screen from the server's command line (the first admin; after
that, admins add people from the Staff tab).

    docker compose exec app python -m app.modules.rx.accounts add --login akash --name "Akash" --role admin

Asks for the password twice (at least 10 characters), or makes a random one with --random and prints it once.
"""

from __future__ import annotations

import argparse
import asyncio
import getpass
import sys

from app.core.config import get_settings
from app.core.db import dispose_engine, init_engine, sessionmaker

from . import auth, store
from .schema import ensure_schema


async def _add(login: str, name: str, role: str, password: str) -> None:
    init_engine(get_settings())
    try:
        async with sessionmaker()() as db:
            await ensure_schema(db)
            if await store.value(db, "SELECT 1 FROM rx_staff WHERE login = :l", {"l": login}):
                raise SystemExit(f"User name {login} is already used")
            sid = await store.value(
                db,
                "INSERT INTO rx_staff (login, name, role, password_hash, created_by)"
                " VALUES (:l, :n, :r, :h, 'command line') RETURNING id",
                {"l": login, "n": name, "r": role, "h": auth.hash_password(password)},
            )
            await store.event(db, "command line", "staff", sid, "staff_added", {"login": login, "role": role})
            await db.commit()
    finally:
        await dispose_engine()


def main(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(prog="python -m app.modules.rx.accounts")
    sub = parser.add_subparsers(dest="command", required=True)
    add = sub.add_parser("add", help="create a staff account")
    add.add_argument("--login", required=True)
    add.add_argument("--name", required=True)
    add.add_argument("--role", choices=auth.ROLES, default="anm")
    add.add_argument("--random", action="store_true", help="make a random password and print it once")
    args = parser.parse_args(argv)
    login = args.login.strip().lower()
    if args.random:
        password = auth.random_password()
    else:
        password = getpass.getpass("Password: ")
        if password != getpass.getpass("Password again: "):
            raise SystemExit("The passwords differ")
    try:
        auth.check_new_password(password)
    except auth.RxError as exc:
        raise SystemExit(exc.message) from exc
    asyncio.run(_add(login, args.name.strip(), args.role, password))
    print(f"Account {login} ({args.role}) created.")
    if args.random:
        print(f"Password (shown once, give it to the person directly): {password}", file=sys.stderr)


if __name__ == "__main__":
    main()
