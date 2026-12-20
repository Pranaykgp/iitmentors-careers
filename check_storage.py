"""Checks your Supabase storage settings: creates a private bucket if needed, uploads a tiny PDF,
makes a temporary link, downloads through it (must be direct, no redirect) and deletes it.
Run:  python check_storage.py"""
import io
import os

import requests
from dotenv import load_dotenv

load_dotenv(".env")
import resume  # noqa: E402

url, key, bucket = resume._cfg()
assert url and key, "Set SUPABASE_URL and SUPABASE_SERVICE_KEY in .env first."
print("project:", url, "| bucket:", bucket)

r = resume._api("GET", "/bucket")
print("1. reach storage:", r.status_code)
assert r.ok, r.text[:200]
if bucket not in [b["name"] for b in r.json()]:
    c = resume._api("POST", "/bucket", json={"name": bucket, "public": False, "file_size_limit": 5 * 1024 * 1024,
                                              "allowed_mime_types": ["application/pdf"]})
    print("   bucket created (private):", c.status_code, c.text[:100] if not c.ok else "")
class F:  # minimal stand-in for an uploaded file
    filename = "t.pdf"
    def read(self, n): return b"%PDF-1.4 storage check"
print("2. upload:", resume.save(0, F()) or "ok")
link = resume.signed_url(0, 120)
print("3. signed link:", "ok" if link else "FAILED", (link or "")[:60] + "...")
d = requests.get(link, allow_redirects=False, timeout=30)
print("4. download:", d.status_code, "| redirect:", d.is_redirect, "| bytes ok:", d.content == b"%PDF-1.4 storage check")
resume.delete(0)
print("5. delete: done")
print("\nALL GOOD" if d.status_code == 200 and not d.is_redirect else "\nPROBLEM: see step 4")
