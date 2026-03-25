"""CLI script for managing users (import roster, create admin, export tokens).

Usage (run from evaluation_server/ directory):
    python -m backend.manage_users import-roster ../26w-cs260r-roster.csv
    python -m backend.manage_users create-admin <email> <first> <last>
    python -m backend.manage_users add-user <email> <first> <last> [--uid UID] [--role student]
    python -m backend.manage_users export-tokens tokens.csv
    python -m backend.manage_users reset-token <email>
    python -m backend.manage_users list-users
"""

import argparse
import csv
import secrets
import sqlite3
import sys
from datetime import datetime

from .config import DB_PATH
from .database import get_db, init_db


def _generate_token():
    return secrets.token_hex(16)


def import_roster(csv_path):
    """Import students from a roster CSV into the users table."""
    init_db()
    conn = get_db()

    with open(csv_path, newline="", encoding="utf-8") as f:
        reader = csv.DictReader(f)
        added = 0
        skipped = 0
        for row in reader:
            email = row["Email"].strip()
            first_name = row["First Name"].strip()
            last_name = row["Last Name"].strip()
            sid = row["SID"].strip() if row.get("SID") else ""

            # UID is the SID; empty SID → NULL uid
            uid = sid if sid else None

            # Skip if email already exists
            existing = conn.execute(
                "SELECT id FROM users WHERE email=?", (email,)
            ).fetchone()
            if existing:
                skipped += 1
                continue

            token = _generate_token()
            try:
                conn.execute(
                    "INSERT INTO users (token, uid, email, first_name, last_name, role, created_at) "
                    "VALUES (?, ?, ?, ?, ?, 'student', ?)",
                    (token, uid, email, first_name, last_name, datetime.now().isoformat())
                )
                added += 1
            except sqlite3.IntegrityError as e:
                print(f"  Warning: skipping {email}: {e}")
                skipped += 1

    conn.commit()
    conn.close()
    print(f"Import complete: {added} added, {skipped} skipped (already exist)")


def create_admin(email, first_name, last_name):
    """Create an admin user. Prints the token to console."""
    init_db()
    conn = get_db()

    existing = conn.execute("SELECT id FROM users WHERE email=?", (email,)).fetchone()
    if existing:
        print(f"Error: user with email '{email}' already exists")
        conn.close()
        sys.exit(1)

    token = _generate_token()
    conn.execute(
        "INSERT INTO users (token, uid, email, first_name, last_name, role, created_at) "
        "VALUES (?, NULL, ?, ?, ?, 'admin', ?)",
        (token, email, first_name, last_name, datetime.now().isoformat())
    )
    conn.commit()
    conn.close()
    print(f"Admin created: {first_name} {last_name} <{email}>")
    print(f"Token: {token}")


def export_tokens(output_path):
    """Export all users' tokens to a CSV file."""
    init_db()
    conn = get_db()
    rows = conn.execute(
        "SELECT first_name, last_name, email, uid, token, role FROM users ORDER BY role, last_name, first_name"
    ).fetchall()
    conn.close()

    with open(output_path, "w", newline="", encoding="utf-8") as f:
        writer = csv.writer(f)
        writer.writerow(["First Name", "Last Name", "Email", "UID", "Token", "Role"])
        for r in rows:
            writer.writerow([r["first_name"], r["last_name"], r["email"],
                             r["uid"] or "", r["token"], r["role"]])

    print(f"Exported {len(rows)} users to {output_path}")


def reset_token(email):
    """Generate a new token for a user."""
    init_db()
    conn = get_db()
    row = conn.execute("SELECT id, first_name, last_name FROM users WHERE email=?", (email,)).fetchone()
    if not row:
        print(f"Error: no user with email '{email}'")
        conn.close()
        sys.exit(1)

    new_token = _generate_token()
    conn.execute("UPDATE users SET token=? WHERE id=?", (new_token, row["id"]))
    conn.commit()
    conn.close()
    print(f"Token reset for {row['first_name']} {row['last_name']} <{email}>")
    print(f"New token: {new_token}")


def add_user(email, first_name, last_name, uid=None, role="student"):
    """Add a single user (e.g. a test user). Prints the token to console."""
    init_db()
    conn = get_db()

    existing = conn.execute("SELECT id FROM users WHERE email=?", (email,)).fetchone()
    if existing:
        print(f"Error: user with email '{email}' already exists")
        conn.close()
        sys.exit(1)

    token = _generate_token()
    conn.execute(
        "INSERT INTO users (token, uid, email, first_name, last_name, role, created_at) "
        "VALUES (?, ?, ?, ?, ?, ?, ?)",
        (token, uid, email, first_name, last_name, role, datetime.now().isoformat())
    )
    conn.commit()
    conn.close()
    print(f"User created: {first_name} {last_name} <{email}> (role={role}, uid={uid or '(none)'})")
    print(f"Token: {token}")


def import_tokens(csv_path):
    """Import users from a tokens CSV (exported by export-tokens).

    This restores users after a DB reinit. Existing users (by email) are
    skipped. The CSV must have columns: First Name, Last Name, Email, UID, Token, Role.
    """
    init_db()
    conn = get_db()

    with open(csv_path, newline="", encoding="utf-8") as f:
        reader = csv.DictReader(f)
        added = 0
        skipped = 0
        for row in reader:
            email = row["Email"].strip()
            first_name = row["First Name"].strip()
            last_name = row["Last Name"].strip()
            uid = row["UID"].strip() if row.get("UID") and row["UID"].strip() else None
            token = row["Token"].strip()
            role = row.get("Role", "student").strip() or "student"

            # Skip if email already exists
            existing = conn.execute(
                "SELECT id FROM users WHERE email=?", (email,)
            ).fetchone()
            if existing:
                skipped += 1
                continue

            try:
                conn.execute(
                    "INSERT INTO users (token, uid, email, first_name, last_name, role, created_at) "
                    "VALUES (?, ?, ?, ?, ?, ?, ?)",
                    (token, uid, email, first_name, last_name, role, datetime.now().isoformat())
                )
                added += 1
            except sqlite3.IntegrityError as e:
                print(f"  Warning: skipping {email}: {e}")
                skipped += 1

    conn.commit()
    conn.close()
    print(f"Import complete: {added} added, {skipped} skipped (already exist)")


def list_users():
    """Print all users in a table."""
    init_db()
    conn = get_db()
    rows = conn.execute(
        "SELECT id, first_name, last_name, email, uid, role, last_login FROM users "
        "ORDER BY role, last_name, first_name"
    ).fetchall()
    conn.close()

    if not rows:
        print("No users found.")
        return

    print(f"{'ID':>4}  {'Name':<30}  {'Email':<35}  {'UID':<15}  {'Role':<8}  {'Last Login'}")
    print("-" * 120)
    for r in rows:
        name = f"{r['first_name']} {r['last_name']}"
        uid = r["uid"] or "(none)"
        login = r["last_login"] or "never"
        print(f"{r['id']:>4}  {name:<30}  {r['email']:<35}  {uid:<15}  {r['role']:<8}  {login}")
    print(f"\nTotal: {len(rows)} users")


def main():
    parser = argparse.ArgumentParser(description="Manage evaluation server users")
    sub = parser.add_subparsers(dest="command")

    p_import = sub.add_parser("import-roster", help="Import students from roster CSV")
    p_import.add_argument("csv_path", help="Path to roster CSV file")

    p_admin = sub.add_parser("create-admin", help="Create an admin user")
    p_admin.add_argument("email", help="Admin email")
    p_admin.add_argument("first_name", help="First name")
    p_admin.add_argument("last_name", help="Last name")

    p_add = sub.add_parser("add-user", help="Add a single user (e.g. test user)")
    p_add.add_argument("email", help="User email")
    p_add.add_argument("first_name", help="First name")
    p_add.add_argument("last_name", help="Last name")
    p_add.add_argument("--uid", default=None, help="Student UID (optional)")
    p_add.add_argument("--role", default="student", choices=["student", "admin"], help="User role")

    p_export = sub.add_parser("export-tokens", help="Export all tokens to CSV")
    p_export.add_argument("output_path", help="Output CSV path")

    p_reset = sub.add_parser("reset-token", help="Reset token for a user")
    p_reset.add_argument("email", help="User email")

    p_import_tokens = sub.add_parser("import-tokens", help="Import users from exported tokens CSV")
    p_import_tokens.add_argument("csv_path", help="Path to tokens CSV file (from export-tokens)")

    sub.add_parser("list-users", help="List all users")

    args = parser.parse_args()

    if args.command == "import-roster":
        import_roster(args.csv_path)
    elif args.command == "create-admin":
        create_admin(args.email, args.first_name, args.last_name)
    elif args.command == "add-user":
        add_user(args.email, args.first_name, args.last_name, uid=args.uid, role=args.role)
    elif args.command == "export-tokens":
        export_tokens(args.output_path)
    elif args.command == "reset-token":
        reset_token(args.email)
    elif args.command == "import-tokens":
        import_tokens(args.csv_path)
    elif args.command == "list-users":
        list_users()
    else:
        parser.print_help()
        sys.exit(1)


if __name__ == "__main__":
    main()
