#!/usr/bin/env python3
"""Send unique tokens to students via email."""

import csv
import smtplib
import sys
import time
from email.mime.text import MIMEText
from email.mime.multipart import MIMEMultipart
from getpass import getpass

# ── Configuration ──────────────────────────────────────────────
CSV_PATH = "tokens.csv"  # Change to your CSV path
SMTP_SERVER = "mail.cs.ucla.edu"
SMTP_PORT = 587
SENDER_EMAIL = ""  # Change this

SUBJECT = "CS260R Mini-Project: Your Access Token"

EMAIL_BODY_TEMPLATE = """\
Hi {first_name},

Here is your unique access token for the CS260R Racing Mini-Project:

    {token}

Please keep this token private — it is tied to your UID {uid}.

To use it, go to the evaluation server http://bolei-gpu03.cs.ucla.edu:8000/ and enter this token when prompted.

If you think any information is incorrect, please contact the course staff immediately by replying to this email.

Best,
CS260R Course Staff
"""

# ── Main ───────────────────────────────────────────────────────

def send_emails(csv_path: str, sender_email: str, sender_password: str, dry_run: bool = False):
    with open(csv_path, newline="") as f:
        reader = csv.DictReader(f)
        rows = list(reader)

    print(f"Loaded {len(rows)} rows from {csv_path}")

    if dry_run:
        print("\n*** DRY RUN — no emails will be sent ***\n")
        for row in rows:
            if row["Role"].strip().lower() != "student":
                print(f"  SKIP (role={row['Role'].strip()}): {row['Email']}")
                continue
            if row['Disable'].strip().lower() == '1':
                print(f"  SKIP (disabled): {row['Email']}")
                continue
            print(f"  Would send to: {row['First Name']} {row['Last Name']} <{row['Email']}>")
            print(f"    Token: {row['Token']}")
        return

    server = smtplib.SMTP(SMTP_SERVER, SMTP_PORT)
    server.starttls()
    server.login(sender_email, sender_password)

    sent, skipped, failed = 0, 0, 0
    for row in rows:
        role = row["Role"].strip().lower()
        if role != "student":
            print(f"  SKIP (role={role}): {row['Email']}")
            skipped += 1
            continue
        if row['Disable'].strip().lower() == '1':
            print(f"  SKIP (disabled): {row['Email']}")
            skipped += 1
            continue

        first_name = row["First Name"].strip()
        email = row["Email"].strip()
        token = row["Token"].strip()
        uid = row["UID"].strip()

        body = EMAIL_BODY_TEMPLATE.format(first_name=first_name, token=token, uid=uid)

        msg = MIMEMultipart()
        msg["From"] = sender_email
        msg["To"] = email
        msg["Subject"] = SUBJECT
        msg.attach(MIMEText(body, "plain"))

        try:
            server.sendmail(sender_email, email, msg.as_string())
            print(f"  SENT: {first_name} <{email}>")
            sent += 1
            time.sleep(3)  # Rate limit — avoid getting flagged as spam
        except Exception as e:
            print(f"  FAIL: {email} — {e}")
            failed += 1

    server.quit()
    print(f"\nDone: {sent} sent, {skipped} skipped, {failed} failed")


if __name__ == "__main__":
    dry_run = "--dry-run" in sys.argv

    password = getpass(f"App password for {SENDER_EMAIL}: ")
    send_emails(CSV_PATH, SENDER_EMAIL, password, dry_run=dry_run)
