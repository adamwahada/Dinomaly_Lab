#!/usr/bin/env python3
"""Manage Dinomaly accounts: python -m backend.cli.manage_users <command>.

Uses the platform database named in the YAML configuration (DINOMALY_CONFIG).
In the Compose deployment:

    docker exec -it dinomaly-backend-1 python -m backend.cli.manage_users list
    docker exec -it dinomaly-backend-1 python -m backend.cli.manage_users password admin@example.com

Passwords are typed at a hidden prompt, never given as arguments. A password
set here is temporary: the person must choose their own at the next sign-in.
"""

from __future__ import annotations

import argparse
import getpass
import sys

from backend.app.config_loader import ConfigError, load_settings
from backend.app.db.engine import create_db_engine, session_factory
from backend.app.services.account_service import AccountError, AccountService


def read_new_password() -> str:
    password = getpass.getpass("Temporary password (8 to 128 characters): ")
    if getpass.getpass("Repeat the password: ") != password:
        raise AccountError(400, "PASSWORD_MISMATCH", "The two passwords are not the same.")
    return password


def parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="Manage Dinomaly accounts (the login is the e-mail).")
    commands = parser.add_subparsers(dest="command", required=True)
    add = commands.add_parser("add", help="Create an account with a temporary password")
    add.add_argument("email")
    add.add_argument("--name", default="", help="Display name (default: from the e-mail)")
    add.add_argument("--admin", action="store_true", help="Make this account an administrator")
    commands.add_parser("list", help="List accounts")
    commands.add_parser("disable", help="Ban an account and end its sessions").add_argument("email")
    commands.add_parser("enable", help="Unban an account").add_argument("email")
    commands.add_parser(
        "password", help="Set a temporary password (e.g. a forgotten administrator password); ends all sessions",
    ).add_argument("email")
    return parser


def main(argv: list[str] | None = None, accounts: AccountService | None = None) -> int:
    args = parser().parse_args(argv)
    if accounts is None:
        try:
            settings = load_settings()
        except ConfigError as error:
            print(error, file=sys.stderr)
            return 2
        accounts = AccountService(session_factory(create_db_engine(settings.database)))
    try:
        if args.command == "add":
            # The terminal is the administrator's: the interface's creation switch does not apply.
            user = accounts.create_user(args.email, read_new_password(), name=args.name, is_admin=args.admin,
                                        check_switch=False)
            print(f"Created {'administrator' if user['isAdmin'] else 'member'} {user['email']} ({user['name']}); "
                  "they choose their own password at the first sign-in.")
        elif args.command == "list":
            for user in accounts.list_users():
                state = ("banned" if not user["isActive"] else
                         "must set a password" if user["mustChangePassword"] else "active")
                kind = "administrator" if user["isAdmin"] else "member"
                print(f"{user['email']}\t{kind}\t{state}\t{user['name']}")
        elif args.command in ("disable", "enable"):
            user_id = accounts.user_id_by_email(args.email)
            accounts.update_user(user_id, is_active=args.command == "enable")
            print(f"{'Unbanned' if args.command == 'enable' else 'Banned'} {args.email.strip().lower()}")
        elif args.command == "password":
            user_id = accounts.user_id_by_email(args.email)
            accounts.reset_password(user_id, read_new_password())
            print(f"Temporary password set for {args.email.strip().lower()}; all their sessions were ended "
                  "and they must choose a new password at the next sign-in.")
    except AccountError as error:
        print(error.message, file=sys.stderr)
        return 2
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
