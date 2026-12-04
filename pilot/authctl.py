"""Provision or revoke pilot accounts from the private server console."""
import argparse
from contextlib import closing
from getpass import getpass
import os
from pathlib import Path
import secrets
import sqlite3

from pilot_auth import ROLE, SCHEMA, USER_NAME, connect, password_hash


def initialize(path):
    if not path.exists():
        os.close(os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600))
    with closing(connect(path)) as db:
        db.execute("PRAGMA journal_mode=WAL")
        db.executescript(SCHEMA)


def add_user(path, username, role, password):
    salt = secrets.token_bytes(16)
    with closing(connect(path)) as db, db:
        db.execute("INSERT INTO pilot_user (username,role,salt,password_hash) VALUES (?,?,?,?)",
                   (username, role, salt, password_hash(password, salt)))


def reset_user(path, username, role, password):
    salt = secrets.token_bytes(16)
    with closing(connect(path)) as db, db:
        updated = db.execute("""UPDATE pilot_user
            SET role=COALESCE(?,role), salt=?, password_hash=?, active=1, failures=0, locked_until=0
            WHERE username=?""", (role, salt, password_hash(password,salt), username))
        if updated.rowcount != 1:
            raise ValueError("账户不存在")
        db.execute("DELETE FROM pilot_session WHERE username=?", (username,))


def disable_user(path, username):
    with closing(connect(path)) as db, db:
        if db.execute("UPDATE pilot_user SET active=0 WHERE username=?", (username,)).rowcount != 1:
            raise ValueError("账户不存在")
        db.execute("DELETE FROM pilot_session WHERE username=?", (username,))


def private_password(path):
    if path:
        with path.open(encoding="utf-8") as stream:
            password = stream.read(1025).rstrip("\r\n")
    else:
        password = getpass("输入账户密码：")
        if password != getpass("确认账户密码："):
            raise ValueError("两次密码不同")
    if not 14 <= len(password) <= 256:
        raise ValueError("密码长度须为 14 至 256 个字符")
    return password


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--db", type=Path, required=True)
    actions = parser.add_subparsers(dest="action", required=True)
    actions.add_parser("init")
    for action in ("add","reset","disable"):
        command = actions.add_parser(action)
        command.add_argument("username")
        if action != "disable":
            command.add_argument("--role", choices=ROLE, required=action == "add")
            command.add_argument("--password-file", type=Path)
    args = parser.parse_args(argv)
    try:
        if args.action == "init":
            initialize(args.db)
        else:
            username = args.username.lower()
            if not USER_NAME.fullmatch(username):
                raise ValueError("用户名须为 3 至 64 位字母、数字或 ._-")
            if args.action == "disable":
                disable_user(args.db, username)
            else:
                update = add_user if args.action == "add" else reset_user
                update(args.db, username, args.role, private_password(args.password_file))
    except ValueError as exc:
        parser.exit(2, str(exc) + "\n")
    except (OSError, sqlite3.Error):
        parser.exit(2, "账户配置操作未完成，请检查权限、账户名和数据库。\n")
    print("账户配置已更新")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
