"""Create an admin (or staff) account. Admins can't sign up through the website, so the first one is made here.

Usage (PostgreSQL running, migrations applied):
    uv run python create_admin.py admin@example.com "Alex Admin"
    uv run python create_admin.py nurse@example.com "Sam Staff" --role staff

The password is asked for twice and never shown (it isn't saved in your shell history either).
"""

import argparse
import getpass
import sys

from app.auth import MIN_PASSWORD_LENGTH, create_user, normalize_email
from app.database import session_factory
from app.errors import AppError


def main() -> int:
    parser = argparse.ArgumentParser(description="Create an admin or staff account.")
    parser.add_argument("email")
    parser.add_argument("full_name")
    parser.add_argument("--role", choices=["admin", "staff"], default="admin")
    args = parser.parse_args()

    password = getpass.getpass(f"Password (at least {MIN_PASSWORD_LENGTH} characters): ")
    if getpass.getpass("Repeat the password: ") != password:
        print("The passwords don't match. Nothing was created.")
        return 1

    try:
        with session_factory() as session, session.begin():
            user = create_user(session, email=args.email, password=password, full_name=args.full_name,
                               role=args.role)
            user_id = user.id
    except AppError as error:
        print(f"Not created: {error.message}")
        return 1

    print(f"Created {args.role} account #{user_id} for {normalize_email(args.email)}. "
          "Log in at /api/auth/login (or the /docs page).")
    return 0


if __name__ == "__main__":
    sys.exit(main())
