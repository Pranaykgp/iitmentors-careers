"""Resume storage. Supabase Storage (private bucket) when SUPABASE_URL and SUPABASE_SERVICE_KEY are set,
otherwise the local `uploads/` folder. At merge time, swap these functions for IIT Mentors' storage.
The service key bypasses all access rules: it belongs only in the server's .env, never in browser code."""
import os

import requests

MAX_BYTES = 5 * 1024 * 1024  # Tsenta's limit
FOLDER = "uploads"           # local fallback, ignored by git


def _cfg():
    return (os.environ.get("SUPABASE_URL", "").strip().rstrip("/"),
            os.environ.get("SUPABASE_SERVICE_KEY", "").strip(),
            os.environ.get("SUPABASE_BUCKET", "resumes").strip())


def remote():
    url, key, _ = _cfg()
    return bool(url and key)


def object_name(user_id):
    return f"u{int(user_id)}.pdf"  # chosen by us, never from the upload's file name


def _api(method, path, **kw):
    url, key, _ = _cfg()
    h = {"apikey": key, **kw.pop("headers", {})}
    if key.startswith("eyJ"):  # legacy service_role keys are JWTs; the newer sb_secret_ keys go in apikey only
        h["Authorization"] = f"Bearer {key}"
    return requests.request(method, f"{url}/storage/v1{path}", headers=h, timeout=30, **kw)


def local_path(user_id):
    return os.path.abspath(os.path.join(FOLDER, object_name(user_id)))


def save(user_id, file_storage):
    """Returns an error message, or None when saved."""
    if not file_storage or not file_storage.filename:
        return "Choose a PDF file first."
    data = file_storage.read(MAX_BYTES + 1)
    if len(data) > MAX_BYTES:
        return "The resume must be 5 MB or smaller."
    if not data.startswith(b"%PDF-"):  # check the content, not just the file name
        return "That file is not a PDF."
    if remote():
        _, _, bucket = _cfg()
        try:
            r = _api("POST", f"/object/{bucket}/{object_name(user_id)}", data=data,
                     headers={"Content-Type": "application/pdf", "x-upsert": "true"})
        except requests.RequestException:
            return "Could not reach the file storage. Try again."
        return None if r.ok else "The file storage refused the upload. Check the storage settings."
    os.makedirs(FOLDER, exist_ok=True)
    with open(local_path(user_id), "wb") as f:
        f.write(data)
    return None


def signed_url(user_id, seconds=86400):
    """A temporary download link to the private file, or None. Tsenta downloads resumes from such a link."""
    if not remote():
        return None
    url, _, bucket = _cfg()
    try:
        r = _api("POST", f"/object/sign/{bucket}/{object_name(user_id)}", json={"expiresIn": seconds})
        path = r.json()["signedURL"] if r.ok else None
    except (requests.RequestException, KeyError, ValueError):
        return None
    if not path:
        return None
    if path.startswith("http"):
        return path
    return url + ("" if path.startswith("/storage/v1") else "/storage/v1") + path


def exists_local(user_id):
    return os.path.exists(local_path(user_id))


def delete(user_id):
    if remote():
        _, _, bucket = _cfg()
        try:
            _api("DELETE", f"/object/{bucket}/{object_name(user_id)}")
        except requests.RequestException:
            pass
    elif exists_local(user_id):
        os.remove(local_path(user_id))
