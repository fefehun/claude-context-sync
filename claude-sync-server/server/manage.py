"""
manage.py — Server-side user administration from the command line.

Run inside the server container (no running server or admin token needed):

  docker compose exec sync-server python -m server.manage create-user alice
  docker compose exec sync-server python -m server.manage create-user admin --admin
  docker compose exec sync-server python -m server.manage list-users
  docker compose exec sync-server python -m server.manage delete-user alice
"""

import argparse
import sys

from . import auth


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(prog="python -m server.manage", description=__doc__,
                                     formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = parser.add_subparsers(dest="command", required=True)

    p_create = sub.add_parser("create-user", help="create a user and print its token (shown once)")
    p_create.add_argument("username")
    p_create.add_argument("--admin", action="store_true", help="grant admin role")

    sub.add_parser("list-users", help="list users")

    p_delete = sub.add_parser("delete-user", help="delete a user (their bundles are kept on disk)")
    p_delete.add_argument("username")

    args = parser.parse_args(argv)
    try:
        if args.command == "create-user":
            token = auth.generate_token(args.username, is_admin=args.admin)
            role = "admin" if args.admin else "user"
            print(f"Created {role} '{args.username}'. Token (shown only once, store it safely):")
            print(token)
        elif args.command == "list-users":
            users = auth.list_users()
            if not users:
                print("No users.")
            for u in users:
                role = "admin" if u["is_admin"] else "user"
                print(f"{u['username']:<32} {role:<6} created {u['created_at'][:19]}")
        elif args.command == "delete-user":
            auth.delete_user(args.username)
            print(f"Deleted user '{args.username}'.")
    except ValueError as e:
        print(f"Error: {e}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
