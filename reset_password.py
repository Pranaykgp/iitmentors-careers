"""Set a new password for one account in the LOCAL database (app.db).
Run:  python reset_password.py
It asks for the account's email and a new password (typed hidden, 6+ characters)."""
import getpass
import sqlite3

from werkzeug.security import generate_password_hash

db = sqlite3.connect("app.db")
accounts = db.execute("SELECT id, email FROM users ORDER BY id").fetchall()
print("Accounts in this database:")
for uid, email in accounts:
    print(f"  {uid}: {email}")

email = input("\nEmail of the account to reset: ").strip().lower()
row = db.execute("SELECT id FROM users WHERE email=?", (email,)).fetchone()
if not row:
    raise SystemExit("No account with that email. Nothing changed.")
pw = getpass.getpass("New password (6+ characters, hidden): ")
if len(pw) < 6 or pw != getpass.getpass("Type it again: "):
    raise SystemExit("Too short, or the two did not match. Nothing changed.")
db.execute("UPDATE users SET pw_hash=? WHERE id=?", (generate_password_hash(pw), row[0]))
db.commit()
print(f"Done. You can now sign in as {email} with the new password.")
