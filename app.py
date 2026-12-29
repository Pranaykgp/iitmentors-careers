import json, os, re, time
import requests
from datetime import datetime, timezone
from functools import wraps
from dotenv import load_dotenv
from flask import Flask, flash, g, jsonify, redirect, render_template, request, send_file, session, url_for
from werkzeug.security import check_password_hash, generate_password_hash

load_dotenv(override=True)  # .env wins over stale values a terminal or editor may have copied
# Direct Tsenta API if a key is set, else Apify (or its offline mock). Both offer the same functions.
if os.environ.get("TSENTA_API_KEY", "").strip():
    import tsenta_client as apify  # noqa: E402
else:
    import apify_client as apify  # noqa: E402
import db as dbm  # noqa: E402
import matching  # noqa: E402
import resume  # noqa: E402
import security  # noqa: E402

app = Flask(__name__)
app.secret_key = security.secret_key()
app.config.update(MAX_CONTENT_LENGTH=6 * 1024 * 1024, SESSION_COOKIE_SAMESITE="Lax")
app.before_request(security.check_csrf)
app.jinja_env.globals["csrf_token"] = security.csrf_token
app.teardown_appcontext(dbm.close_db)
dbm.init_db()

FREE_CREDITS = int(os.environ.get("FREE_TRIAL_CREDITS", "3"))
PENDING = ("queued",)
FAILED_TERMINAL = ("failed", "refused", "rejected")


def now(): return datetime.now(timezone.utc).isoformat(timespec="seconds")
def dev(): return os.environ.get("DEV_MODE", "false").lower() == "true"
def live_allowed(): return os.environ.get("ALLOW_LIVE_APPLY", "false").lower() == "true" and not apify.is_mock()


@app.context_processor
def inject():
    u = None
    if "uid" in session:
        d = dbm.get_db()
        u = d.execute("SELECT * FROM users WHERE id=?", (session["uid"],)).fetchone()
        g.user_bal = dbm.balance(d, session["uid"]) if u else 0
    return dict(user=u, bal=getattr(g, "user_bal", 0), mock=apify.is_mock(), live=live_allowed(), dev=dev())


def login_required(f):
    @wraps(f)
    def w(*a, **k):
        if "uid" not in session:
            return redirect(url_for("auth"))
        return f(*a, **k)
    return w


def uid(): return session["uid"]


# ---------- credits (append-only ledger) ----------
def add_ledger(d, user_id, amount, reason, ref=None):
    d.execute("INSERT INTO ledger(user_id,amount,reason,ref) VALUES(?,?,?,?)", (user_id, amount, reason, ref))


def refund_once(d, app_row, reason):
    """Idempotent: the 'refunded' flag guarantees one refund per application."""
    cur = d.execute("UPDATE applications SET refunded=1 WHERE id=? AND refunded=0", (app_row["id"],))
    if cur.rowcount:
        add_ledger(d, app_row["user_id"], 1, reason, f"app:{app_row['id']}")


# ---------- auth ----------
@app.route("/", methods=["GET", "POST"])
@app.route("/auth", methods=["GET", "POST"])
def auth():
    if request.method == "POST":
        d = dbm.get_db()
        email, pw = request.form["email"].strip().lower(), request.form["password"]
        row = d.execute("SELECT * FROM users WHERE email=?", (email,)).fetchone()
        key = (request.remote_addr, email)
        if request.form["action"] == "signup":
            if row or len(pw) < 6 or "@" not in email:
                flash("Use a new email and a password of 6+ characters.", "error")
                return redirect(url_for("auth"))
            cur = d.execute("INSERT INTO users(email,pw_hash) VALUES(?,?)", (email, generate_password_hash(pw)))
            add_ledger(d, cur.lastrowid, FREE_CREDITS, "free_trial")
            d.commit(); session.clear(); session["uid"] = cur.lastrowid
            return redirect(url_for("profile"))
        if security.too_many_attempts(key):
            flash("Too many failed attempts. Try again in 15 minutes.", "error"); return redirect(url_for("auth"))
        if not row or not check_password_hash(row["pw_hash"], pw):
            security.record_fail(key)
            flash("Wrong email or password.", "error"); return redirect(url_for("auth"))
        security.clear_fails(key)
        session.clear(); session["uid"] = row["id"]
        return redirect(url_for("dashboard"))
    if "uid" in session:
        return redirect(url_for("dashboard"))
    return render_template("auth.html", free=FREE_CREDITS)


@app.get("/logout")
def logout():
    session.clear(); return redirect(url_for("auth"))


# ---------- profile ----------
SENIORITY = ("INTERNSHIP", "ENTRY_LEVEL", "MID_LEVEL", "EXPERIENCED")
LEVELS = [("INTERNSHIP", "Internship"), ("ENTRY_LEVEL", "Entry level"), ("MID_LEVEL", "Mid level"), ("EXPERIENCED", "Experienced")]
FAMILIES = [("SOFTWARE_ENGINEERING", "Software engineering"), ("DATA_SCIENCE", "Data science"), ("PRODUCT_MANAGEMENT", "Product management"),
            ("DESIGN", "Design"), ("FINANCE", "Finance"), ("CONSULTING", "Consulting"), ("MARKETING", "Marketing"),
            ("SALES", "Sales"), ("OPERATIONS", "Operations")]
PROFILE_TEXT = ("first_name", "last_name", "phone", "zip", "city", "state", "resume_url", "auth_us", "needs_sponsor",
                "roles", "locations", "seniority", "avoid", "skills", "street", "linkedin", "github", "portfolio",
                "visa_status", "years_exp", "relocate")
US_STATES = set("AL AK AZ AR CA CO CT DE DC FL GA HI ID IL IN IA KS KY LA ME MD MA MI MN MS MO MT NE NV NH NJ NM NY NC ND OH OK OR PA RI SC "
                "SD TN TX UT VT VA WA WV WI WY PR GU VI AS MP".split())
VISAS = [("", "Not applicable / prefer to answer per job"), ("US_CITIZEN", "US citizen"), ("PERMANENT_RESIDENT", "Permanent resident (green card)"),
         ("F1", "F-1 student"), ("OPT", "F-1 OPT"), ("CPT", "F-1 CPT"), ("H1B", "H-1B"), ("H4_EAD", "H-4 EAD"), ("J1", "J-1"),
         ("L1", "L-1"), ("L2_EAD", "L-2 EAD"), ("E3", "E-3"), ("TN", "TN"), ("O1", "O-1"), ("H2B", "H-2B"), ("OTHER", "Other")]
MONTH = re.compile(r"\d{4}-\d{2}")


def _rows(prefix, count, keys, required):
    rows = []
    for i in range(count):
        r = {k: request.form.get(f"{prefix}{i}_{k}", "").strip() for k in keys}
        if all(r[k] for k in required):
            rows.append(r)
    return rows


@app.route("/profile", methods=["GET", "POST"])
@login_required
def profile():
    d = dbm.get_db()
    if request.method == "POST":
        f = {k: request.form.get(k, "").strip() for k in PROFILE_TEXT}
        if not re.fullmatch(r"\d{5}", f["zip"]):
            flash("Enter a 5-digit US ZIP code. IIT Mentors applications currently support US addresses only.", "error")
            return redirect(url_for("profile", tab="details"))
        f["state"] = f["state"].upper()
        if f["state"] not in US_STATES:
            flash("Enter your US state as its two-letter code, like CA or MA. Employers' forms reject anything else.", "error")
            return redirect(url_for("profile", tab="details"))
        if not f["city"] or not f["street"]:
            flash("City and street address are required: many employers' forms fail without them.", "error")
            return redirect(url_for("profile", tab="details"))
        for k in ("auth_us", "needs_sponsor", "relocate"):
            if f[k] not in ("yes", "no"): f[k] = ""
        if f["visa_status"] not in dict(VISAS): f["visa_status"] = ""
        for k in ("linkedin", "github", "portfolio"):
            if f[k] and not re.match(r"https?://\S+$", f[k]):
                flash(f"The {k} link must start with http:// or https://.", "error")
                return redirect(url_for("profile", tab="details"))
        try: f["years_exp"] = str(min(max(0, float(f["years_exp"])), 70)).rstrip("0").rstrip(".") if f["years_exp"] else ""
        except ValueError: f["years_exp"] = ''
        if f["seniority"] not in SENIORITY: f["seniority"] = ""
        try: salary = min(max(0, int(request.form.get("salary_min") or 0)), 10_000_000)
        except ValueError: salary = 0
        work = _rows("work", 3, ("employer", "title", "start", "end", "location", "description"), ("employer", "title", "start"))
        work = [w for w in work if MONTH.fullmatch(w["start"]) and (not w["end"] or MONTH.fullmatch(w["end"]))]
        edu = _rows("edu", 2, ("school", "degree", "field", "start", "end"), ("school",))
        for e in edu:
            for k in ("start", "end"):
                if e[k] and not MONTH.fullmatch(e[k]): e[k] = ""
        d.execute("""UPDATE users SET first_name=?,last_name=?,phone=?,zip=?,city=?,state=?,resume_url=?,auth_us=?,needs_sponsor=?,
                     roles=?,locations=?,seniority=?,avoid=?,skills=?,street=?,linkedin=?,github=?,portfolio=?,visa_status=?,years_exp=?,
                     relocate=?,salary_min=?,work_json=?,edu_json=? WHERE id=?""",
                  (*f.values(), salary, json.dumps(work), json.dumps(edu), uid()))
        d.commit(); flash("Profile saved.", "ok")
        return_tab = "details"
        if "drive.google.com" in f["resume_url"]:
            flash("Saved, but a Google Drive link won't work for real applications: it opens a viewer page, not the PDF file.", "error")
        return redirect(url_for("profile", tab="details"))
    gmail = None
    if hasattr(apify, "gmail_status"):  # direct Tsenta API only
        try:
            gmail = apify.gmail_status(f"u{uid()}")
        except apify.ApifyError as e:
            gmail = {"error": str(e)}
    u = d.execute("SELECT * FROM users WHERE id=?", (uid(),)).fetchone()
    has = bool(u["resume_stored"]) or (not resume.remote() and resume.exists_local(uid()))
    pad = lambda rows, n: (rows + [{}] * n)[:n]
    tab = request.args.get("tab")
    if tab not in ("resume", "cover", "details"):
        tab = "details" if profile_problem(u) else "resume"
    return render_template("profile.html", tab=tab, visas=VISAS, gmail=gmail, has_resume=has, storage_remote=resume.remote(), levels=LEVELS,
                           work=pad(json.loads(u["work_json"] or "[]"), 3), edu=pad(json.loads(u["edu_json"] or "[]"), 2))


@app.post("/resume")
@login_required
def resume_upload():
    err = resume.save(uid(), request.files.get("resume"))
    if not err:
        d = dbm.get_db(); d.execute("UPDATE users SET resume_stored=1 WHERE id=?", (uid(),)); d.commit()
    flash(err or "Resume uploaded.", "error" if err else "ok")
    return redirect(url_for("profile", tab="resume"))


@app.get("/resume")
@login_required
def resume_download():  # only ever the signed-in user's own file
    if resume.remote():
        link = resume.signed_url(uid(), 60)  # a one-minute link to the private file
        return redirect(link) if link else redirect(url_for("profile"))
    if not resume.exists_local(uid()):
        return redirect(url_for("profile"))
    return send_file(resume.local_path(uid()), mimetype="application/pdf", as_attachment=True, download_name="resume.pdf")


@app.get("/resume/view")
@login_required
def resume_view():
    """The signed-in user's own resume, shown inline for the preview. Fetched server-side so the private link never reaches the browser."""
    from flask import Response
    data = None
    if resume.remote():
        link = resume.signed_url(uid(), 60)
        try:
            r = requests.get(link, timeout=15) if link else None
            if r is not None and r.ok and len(r.content) <= 6 * 1024 * 1024 and r.content[:5] == b"%PDF-":
                data = r.content
        except requests.RequestException:
            pass
    elif resume.exists_local(uid()):
        data = open(resume.local_path(uid()), "rb").read()
    if not data:
        return ("", 404)
    return Response(data, mimetype="application/pdf", headers={"Content-Disposition": "inline; filename=resume.pdf",
                                                                 "X-Content-Type-Options": "nosniff", "Cache-Control": "private, no-store"})


@app.post("/profile/cover")
@login_required
def cover_save():
    d = dbm.get_db()
    d.execute("UPDATE users SET cover_letter=? WHERE id=?", (request.form.get("cover_letter", "").strip()[:4000], uid())); d.commit()
    flash("Cover letter saved.", "ok")
    return redirect(url_for("profile", tab="cover"))


@app.post("/resume/delete")
@login_required
def resume_delete():
    resume.delete(uid()); flash("Resume deleted.", "ok")
    d = dbm.get_db(); d.execute("UPDATE users SET resume_stored=0 WHERE id=?", (uid(),)); d.commit()
    return redirect(url_for("profile", tab="resume"))


@app.errorhandler(413)
def too_large(_):
    flash("The resume must be 5 MB or smaller.", "error")
    return redirect(url_for("profile"))


@app.post("/gmail/<action>")
@login_required
def gmail_action(action):
    if not hasattr(apify, "gmail_link") or action not in ("connect", "disconnect"):
        return redirect(url_for("profile", tab="details"))
    u = dbm.get_db().execute("SELECT * FROM users WHERE id=?", (uid(),)).fetchone()
    try:
        if action == "connect":  # Tsenta refuses any Google account other than this email
            return redirect(apify.gmail_link(f"u{uid()}", u["email"]))
        apify.gmail_disconnect(f"u{uid()}")
        flash("Gmail disconnected.", "ok")
    except apify.ApifyError as e:
        flash(str(e), "error")
    return redirect(url_for("profile", tab="details"))


def profile_problem(u):
    miss = [n for n, k in (("first name", "first_name"), ("last name", "last_name"), ("phone", "phone"), ("ZIP", "zip"),
                           ("street address", "street"), ("city", "city")) if not u[k]]
    if (u["state"] or "").upper() not in US_STATES:
        miss.append("state (two-letter code)")
    return f"Complete your profile first (missing: {', '.join(miss)}). Many employers' forms fail without these." if miss else None


def candidate_of(u):
    c = {"firstName": u["first_name"], "lastName": u["last_name"], "email": u["email"], "phone": u["phone"], "zip": u["zip"]}
    if u["city"]: c["city"] = u["city"]
    if (u["state"] or "").upper() in US_STATES: c["state"] = u["state"].upper()
    if u["street"]: c["streetAddress"] = u["street"]
    links = {k: u[k] for k in ("linkedin", "github", "portfolio") if u[k]}
    if links: c["links"] = links
    if u["visa_status"]: c["visaStatus"] = u["visa_status"]
    if u["years_exp"]:
        try: c["yearsOfExperience"] = float(u["years_exp"])
        except ValueError: pass
    if u["salary_min"]: c["expectedAnnualSalary"] = int(u["salary_min"])
    if u["relocate"]: c["willingToRelocate"] = u["relocate"] == "yes"
    if u["auth_us"]: c["authorizedToWorkInUS"] = u["auth_us"] == "yes"       # only sent when the user told us
    if u["needs_sponsor"]: c["needsSponsorship"] = u["needs_sponsor"] == "yes"
    skills = matching.terms(u["skills"])[:100]
    if skills: c["skills"] = skills
    work = json.loads(u["work_json"] or "[]")
    if work:
        c["workHistory"] = [{"employer": w["employer"], "title": w["title"], "start": w["start"], "end": w["end"] or None,
                             **{k: w[k] for k in ("location", "description") if w.get(k)}} for w in work]
    edu = json.loads(u["edu_json"] or "[]")
    if edu:
        c["education"] = [{**{k: e[k] for k in ("school", "degree", "field", "start", "end") if e.get(k)},
                           **({"current": True} if e.get("start") and not e.get("end") else {})} for e in edu]
    return c


# ---------- jobs ----------
SEARCH_KEYS = ("query", "country", "workplaceType", "sponsorship", "onlyH1b", "jobType", "roleFamily", "salaryMin",
               "state", "city", "postedWithinDays")


def safe_next(default):
    n = request.form.get("next") or ""
    return n if n.startswith("/") and not n.startswith("//") else default


@app.get("/jobs")
@login_required
def jobs():
    d = dbm.get_db()
    u = d.execute("SELECT * FROM users WHERE id=?", (uid(),)).fetchone()
    q = {k: request.args.get(k, "").strip() for k in SEARCH_KEYS}
    results, note = [], None
    if any(v for k, v in q.items() if k != "country") or q["country"] not in ("", "US"):
        if apify.is_mock():
            results, note = apify.demo_jobs(), "Mock mode: showing the sample jobs."
        else:
            inp = {"maxJobs": 10, "onlyApplicable": True,
                   **{k: v for k, v in q.items() if v and k not in ("onlyH1b", "salaryMin", "postedWithinDays")}}
            if q["onlyH1b"]: inp["onlyH1bEmployers"] = True
            if q["salaryMin"].isdigit(): inp["salaryMin"] = int(q["salaryMin"])
            inp["postedWithinDays"] = int(q["postedWithinDays"]) if q["postedWithinDays"] in ("7", "14", "30") else 7
            try:
                results = [r for r in apify.search_jobs(inp, float(os.environ.get("MAX_CHARGE_SEARCH_USD", "0.10"))) if r.get("url")]
                if not results and apify.__name__ == "tsenta_client":
                    note = "No jobs matched. Try fewer filters or different words."
                elif not results:
                    note = "Search returned no jobs (a free Apify plan returns none). Showing sample jobs instead."
                    results = apify.demo_jobs()
            except apify.ApifyError as e:
                if live_allowed():  # never offer the fake sample jobs next to a real "Apply" button
                    note, results = "Job search isn't available right now. Paste a job link below instead.", []
                else:
                    note, results = f"Search unavailable ({e}). Showing sample jobs instead.", apify.demo_jobs()
    passed = {r[0] for r in d.execute("SELECT url FROM passes WHERE user_id=?", (uid(),))}
    results = [r for r in results if r["url"] not in passed]
    saved = {r["url"]: json.loads(r["data"]) for r in d.execute("SELECT url, data FROM saved WHERE user_id=?", (uid(),))}
    show_saved = request.args.get("saved") == "1"
    if show_saved: results, note = list(saved.values()), None
    if u["roles"] or u["seniority"]:
        for r in results:
            s = matching.fit_score(u, r)
            if s is not None: r["score"], r["fit"] = s, matching.label(s)
    results.sort(key=lambda r: -(r.get("score") or 0))   # best match first
    return render_template("jobs.html", q=q, results=results, note=note, levels=LEVELS, families=FAMILIES,
                           saved=set(saved), show_saved=show_saved, n_saved=len(saved),
                           suggested=[] if results or note or show_saved else matching.feed_for(d, u, 10))  # cached matches: uses no search quota


@app.post("/pass")
@login_required
def pass_job():
    d = dbm.get_db()
    if request.form.get("url", "").startswith("http"):
        d.execute("INSERT OR IGNORE INTO passes(user_id,url) VALUES(?,?)", (uid(), request.form["url"]))
        d.commit()
    return redirect(safe_next(url_for("dashboard")))


@app.post("/save")
@login_required
def save_job():
    """Bookmark (or un-bookmark) a job. Keeps only the public listing fields we already showed."""
    d = dbm.get_db()
    url = request.form.get("url", "")
    if url.startswith("http"):
        if d.execute("SELECT 1 FROM saved WHERE user_id=? AND url=?", (uid(), url)).fetchone():
            d.execute("DELETE FROM saved WHERE user_id=? AND url=?", (uid(), url))
        else:
            keep = {k: request.form.get(k, "")[:200] for k in ("title", "companyName", "workplaceType", "location")}
            data = {"url": url, "title": keep["title"], "companyName": keep["companyName"], "workplaceType": keep["workplaceType"],
                    "locations": [keep["location"]] if keep["location"] else []}
            if request.form.get("score", "").isdigit():
                data["score"] = int(request.form["score"]); data["fit"] = matching.label(data["score"])
            d.execute("INSERT OR IGNORE INTO saved(user_id,url,data) VALUES(?,?,?)", (uid(), url, json.dumps(data)))
        d.commit()
    return redirect(safe_next(url_for("jobs")))


# ---------- apply ----------
NOT_SUPPORTED = {
    "job_board_link": "That's a job-board link (like LinkedIn or Indeed). Use the employer's own job page.",
    "assessment_required": "This employer makes candidates take an assessment first, so it can't be applied to automatically.",
    "sign_in_required": "This employer needs a sign-in we can't do, so it can't be applied to automatically.",
    "unsupported_ats": "This employer's application system isn't supported yet. Choose another job.",
    "blocked_employer": "This employer doesn't allow automated applications. Choose another job.",
    "restricted_job": "This job can't be applied to automatically. Choose another job.",
    "site_paused": "Applications on this employer's site are paused right now. Try again later.",
    "invalid_job_url": "That doesn't look like a valid job link.",
}


def start_application(d, u, url, title="", company="", review=True):
    """Check everything, reserve one credit and start one application. Returns (ok, message, page_to_show)."""
    d.rollback()
    if not url.startswith("http"):
        return False, "Enter a valid job URL.", "jobs"
    if (p := profile_problem(u)):
        return False, p, "profile"
    sandbox = not live_allowed()
    resume_link = u["resume_url"]
    if not sandbox and u["resume_stored"] and resume.remote():
        resume_link = resume.signed_url(u["id"]) or resume_link  # temporary link to the private file
    if not sandbox and not resume_link:
        return False, "Upload your resume (or add a public resume URL) on your profile for live applications.", "profile"
    if not sandbox and hasattr(apify, "gmail_status"):  # live applications need the verification codes
        try:
            connected = apify.gmail_status(f"u{u['id']}")["connected"]
        except apify.ApifyError:
            connected = False
        if not connected:
            return False, "Connect your Gmail on the profile page before applying.", "profile"
    chk = apify.check_job(url) if hasattr(apify, "check_job") else None  # free: no credit used
    if chk and chk.get("supported") is False:
        return False, NOT_SUPPORTED.get(chk.get("reason"), "This job can't be applied to automatically. Choose another job."), "jobs"
    if chk and chk.get("reviewSupported") is False and review:
        if not u["skip_review_ok"]:
            return False, ("This employer's system can't pause for your review. Turn on \"send it anyway\" in Settings to apply to "
                           "these employers, or choose another job."), "settings"
        review = False  # known up front: send straight away instead of failing first
    d.execute("BEGIN IMMEDIATE")  # one apply at a time from the check until the credit is reserved
    if d.execute("SELECT 1 FROM applications WHERE user_id=? AND job_url=? AND status NOT IN ('failed','refused','rejected')",
                 (u["id"], url)).fetchone():
        d.rollback(); return False, "You already applied to this job.", "applications"
    cap = u["daily_cap"] or 10
    today = d.execute("SELECT COUNT(*) FROM applications WHERE user_id=? AND date(created)=date('now') "
                      "AND status NOT IN ('failed','refused','rejected')", (u["id"],)).fetchone()[0]
    if today >= cap:
        d.rollback(); return False, f"Daily limit of {cap} applications reached. You can change it in Settings.", "applications"
    if dbm.balance(d, u["id"]) < 1:
        d.rollback(); return False, "No credits left.", "credits"
    app_id = d.execute("INSERT INTO applications(user_id,job_url,job_title,company,sandbox,consent_at) VALUES(?,?,?,?,?,?)",
                       (u["id"], url, title, company, int(sandbox), now())).lastrowid
    add_ledger(d, u["id"], -1, "apply_reserved", f"app:{app_id}")
    d.commit()
    run_input = {"mode": "apply", "sandbox": sandbox, "jobUrls": [url], "candidate": candidate_of(u),
                 "candidateId": f"u{u['id']}", "reviewBeforeSubmit": review, "waitMinutes": 4}
    if not sandbox:
        run_input["resumeUrl"] = resume_link
    if u["cover_letter"]:
        run_input["coverLetter"] = u["cover_letter"]
    try:
        cap_usd = float(os.environ.get("MAX_CHARGE_APPLY_USD", "0.50"))
        try:
            run = apify.start_run(run_input, cap_usd)
        except apify.ApifyError as e:
            # This employer's system can't pause. Retry once without review, but only if the user chose that in Settings.
            if review and "stop for review" in str(e) and u["skip_review_ok"]:
                review = False
                run = apify.start_run(dict(run_input, reviewBeforeSubmit=False), cap_usd)
            else:
                raise
        d.execute("UPDATE applications SET run_id=?, no_review=? WHERE id=?", (run["id"], 0 if review else 1, app_id))
        d.commit()
        return True, "", "applications"
    except apify.ApifyError as e:
        d.execute("UPDATE applications SET status='failed', error=? WHERE id=?", (str(e), app_id))
        refund_once(d, d.execute("SELECT * FROM applications WHERE id=?", (app_id,)).fetchone(), "start_failed_refund")
        d.commit()
        if "stop for review" in str(e):
            return False, ("This employer's application system can't pause for your review, so it was not started and your credit was "
                           "refunded. Choose another job, or on My applications you can apply without review if you are comfortable with that."), "applications"
        return False, f"Could not start application: {e}", "applications"


def current_user(d):
    return d.execute("SELECT * FROM users WHERE id=?", (uid(),)).fetchone()


@app.post("/apply")
@login_required
def apply():
    d = dbm.get_db()
    if not request.form.get("consent"):
        flash("Please tick the consent box to apply to this employer.", "error"); return redirect(safe_next(url_for("jobs")))
    ok, msg, page = start_application(d, current_user(d), request.form["job_url"].strip(),
                                      request.form.get("title", ""), request.form.get("company", ""),
                                      review=not request.form.get("no_review"))
    if not ok:
        flash(msg, "error")
    return redirect(url_for(page))


@app.post("/apply-batch")
@login_required
def apply_batch():
    """Apply to several matches at once. Each still stops at its own review screen: nothing is sent without approval."""
    d = dbm.get_db()
    urls = request.form.getlist("url")[:5]
    if not urls:
        flash("Tick at least one job.", "error"); return redirect(url_for("dashboard"))
    if not request.form.get("consent"):
        flash("Please tick the consent box to apply to these employers.", "error"); return redirect(url_for("dashboard"))
    u, started, problems = current_user(d), 0, []
    for url in urls:
        row = d.execute("SELECT data FROM feed WHERE user_id=? AND url=?", (uid(), url)).fetchone()
        job = json.loads(row["data"]) if row else {}
        ok, msg, page = start_application(d, u, url, job.get("title", ""), job.get("companyName", ""))
        if ok:
            started += 1
        else:
            problems.append(msg)
            if page in ("profile", "credits"):  # nothing else will work until this is fixed
                break
    if started:
        flash(f"Started {started} application{'s' if started > 1 else ''}. Review each one before it is sent.", "ok")
    for m in dict.fromkeys(problems):
        flash(m, "error")
    return redirect(url_for("applications"))


def classify(item):
    s = (item or {}).get("status", "")
    return {"SUBMITTED": "submitted", "NEEDS_REVIEW": "needs_review", "QUEUED": "in_progress",
            "SUBMITTING": "in_progress", "WAITING_FOR_GMAIL": "gmail_required", "REJECTED": "rejected",
            "REFUSED": "refused"}.get(s, "failed")


def reconcile(d, row):
    """Look at the Apify run for this application and update status / refund credits."""
    if row["status"] not in PENDING or not row["run_id"]:
        return row
    run = apify.get_run(row["run_id"])
    if run["status"] not in apify.TERMINAL:
        return row
    item, status, err = None, "failed", None
    if run["status"] == "SUCCEEDED":
        items = apify.get_items(run["defaultDatasetId"])
        item = items[0] if items else None
        status = classify(item)
        e = (item or {}).get("error")
        msg = e.get("message") if isinstance(e, dict) else e
        err = msg or (item or {}).get("failureReason")
    else:
        err = f"Run {run['status']}"
    if status == "gmail_required":
        out = apify.get_output(run.get("defaultKeyValueStoreId", ""))
        item = {**(item or {}), "gmailConnectUrl": out.get("gmailConnectUrl")}
    d.execute("UPDATE applications SET status=?, detail=?, error=?, tsenta_application_id=COALESCE(?,tsenta_application_id), updated=? WHERE id=?",
              (status, json.dumps(item) if item else None, err, (item or {}).get("applicationId"), now(), row["id"]))
    row = d.execute("SELECT * FROM applications WHERE id=?", (row["id"],)).fetchone()
    if status in FAILED_TERMINAL:
        refund_once(d, row, "apply_failed_refund")
    d.commit()
    return d.execute("SELECT * FROM applications WHERE id=?", (row["id"],)).fetchone()


@app.get("/applications")
@login_required
def applications():
    d = dbm.get_db()
    rows = d.execute("SELECT * FROM applications WHERE user_id=? ORDER BY id DESC", (uid(),)).fetchall()
    rows = [reconcile(d, r) if r["status"] in PENDING else r for r in rows]
    return render_template("applications.html", rows=rows, detail=lambda r: json.loads(r["detail"]) if r["detail"] else {})


@app.get("/api/pending")
@login_required
def api_pending():
    d = dbm.get_db()
    n = 0
    for r in d.execute("SELECT * FROM applications WHERE user_id=? AND status='queued'", (uid(),)).fetchall():
        try:
            if reconcile(d, r)["status"] not in PENDING: n += 1
        except apify.ApifyError:
            pass
    still = d.execute("SELECT COUNT(*) FROM applications WHERE user_id=? AND status='queued'", (uid(),)).fetchone()[0]
    return jsonify(changed=n, pending=still)


@app.get("/applications/<int:aid>/review")
@login_required
def review_form(aid):
    d = dbm.get_db()
    r = d.execute("SELECT * FROM applications WHERE id=? AND user_id=?", (aid, uid())).fetchone()
    if not r or r["status"] != "needs_review":
        return redirect(url_for("applications"))
    det = json.loads(r["detail"] or "{}")
    rv = det.get("review") or {}
    fields = rv.get("fields") or []
    return render_template("review.html", r=r, fields=fields, review_id=rv.get("reviewId") or det.get("reviewId"))


@app.post("/applications/<int:aid>/review")
@login_required
def review_submit(aid):
    d = dbm.get_db()
    r = d.execute("SELECT * FROM applications WHERE id=? AND user_id=?", (aid, uid())).fetchone()
    if not r or r["status"] != "needs_review":
        return redirect(url_for("applications"))
    decision = request.form["decision"]
    if decision not in ("approve", "reject"):
        return redirect(url_for("applications"))
    if decision == "reject":
        # Rejected forms are never charged by Tsenta: end it and refund the credit.
        try:
            apify.start_run({"mode": "review", "sandbox": bool(r["sandbox"]), "candidate": candidate_of(
                d.execute("SELECT * FROM users WHERE id=?", (uid(),)).fetchone()), "candidateId": f"u{uid()}",
                "applicationId": r["tsenta_application_id"], "reviewId": request.form.get("review_id"),
                "decision": "reject"}, 0.10)
        except apify.ApifyError:
            pass
        d.execute("UPDATE applications SET status='rejected', updated=? WHERE id=?", (now(), aid))
        refund_once(d, d.execute("SELECT * FROM applications WHERE id=?", (aid,)).fetchone(), "rejected_refund")
        d.commit(); flash("Application cancelled. Credit refunded.", "ok")
        return redirect(url_for("applications"))
    edits = [{"fieldId": k[2:], "value": v} for k, v in request.form.items() if k.startswith("f_") and v.strip()]
    u = d.execute("SELECT * FROM users WHERE id=?", (uid(),)).fetchone()
    inp = {"mode": "review", "sandbox": bool(r["sandbox"]), "candidate": candidate_of(u), "candidateId": f"u{uid()}",
           "applicationId": r["tsenta_application_id"], "reviewId": request.form.get("review_id"),
           "decision": "approve", "edits": edits, "waitMinutes": 4}
    try:
        run = apify.start_run(inp, float(os.environ.get("MAX_CHARGE_APPLY_USD", "0.50")))
    except apify.ApifyError as e:
        flash(f"Could not submit: {e}", "error"); return redirect(url_for("applications"))
    d.execute("UPDATE applications SET status='queued', run_id=?, updated=? WHERE id=?", (run["id"], now(), aid))
    d.commit(); flash("Approved. Submitting…", "ok")
    return redirect(url_for("applications"))


# ---------- dashboard ----------
GROUPS = {"submitted": ("submitted",), "progress": ("queued", "in_progress"),
          "needs": ("needs_review", "gmail_required"), "failed": ("failed", "refused", "rejected")}
GROUP_LABELS = [("all", "All"), ("submitted", "Submitted"), ("progress", "In flight"), ("needs", "Needs you"), ("failed", "Failed"), ("skipped", "Skipped")]


@app.get("/dashboard")
@login_required
def dashboard():
    d = dbm.get_db()
    u = current_user(d)
    note = None
    if not u["feed_at"] and matching.terms(u["roles"]):  # first visit after setting roles: fetch matches once
        _, note = matching.refresh_feed(d, u, apify)
        u = current_user(d)
    matches = matching.feed_for(d, u, 10)
    rows = d.execute("SELECT * FROM applications WHERE user_id=? ORDER BY id DESC", (uid(),)).fetchall()
    rows = [reconcile(d, r) if r["status"] in PENDING else r for r in rows]
    counts = {g: sum(1 for r in rows if r["status"] in st) for g, st in GROUPS.items()}
    counts["all"] = len(rows)
    counts["skipped"] = d.execute("SELECT COUNT(*) FROM passes WHERE user_id=?", (uid(),)).fetchone()[0]
    tab = request.args.get("tab", "all") if request.args.get("tab") in (*GROUPS, "skipped") else "all"
    skipped = [r[0] for r in d.execute("SELECT url FROM passes WHERE user_id=? ORDER BY rowid DESC LIMIT 50", (uid(),))] if tab == "skipped" else []
    text = request.args.get("q", "").strip().lower()
    shown = [r for r in rows if (tab == "all" or (tab != "skipped" and r["status"] in GROUPS[tab]))
             and (not text or text in f"{r['company']} {r['job_title']}".lower())]
    return render_template("dashboard.html", matches=matches, rows=shown, skipped=skipped, counts=counts, tab=tab, q=text, note=note,
                           tabs=GROUP_LABELS, has_roles=bool(matching.terms(u["roles"])), cap=u["daily_cap"] or 10)


@app.post("/feed/refresh")
@login_required
def feed_refresh():
    d = dbm.get_db()
    u = current_user(d)
    if d.execute("SELECT 1 FROM users WHERE id=? AND feed_at > datetime('now','-10 minutes')", (uid(),)).fetchone():
        flash("Your matches were refreshed a moment ago. Try again in a few minutes.", "info")
    else:
        n, msg = matching.refresh_feed(d, u, apify)
        flash(msg or f"Found {n} matching job{'s' if n != 1 else ''}.", "error" if msg else "ok")
    return redirect(url_for("dashboard"))


# ---------- auto apply (settings and preview only: nothing is applied automatically) ----------
QUALITY = [(75, "Excellent and better"), (66, "Strong and better"), (60, "Good and better"), (55, "Stretch and better")]
MAX_LANES = 5
TIME = re.compile(r"([01]\d|2[0-3]):[0-5]\d")


@app.get("/auto-apply")
@login_required
def auto_apply():
    d = dbm.get_db()
    lanes = d.execute("SELECT * FROM lanes WHERE user_id=? ORDER BY id", (uid(),)).fetchall()
    preview = session.pop("preview", None)
    return render_template("auto_apply.html", u=current_user(d), lanes=lanes, quality=QUALITY, levels=LEVELS,
                           max_lanes=MAX_LANES, preview=preview, used_today=d.execute(
                               "SELECT COUNT(*) FROM applications WHERE user_id=? AND date(created)=date('now')", (uid(),)).fetchone()[0])


@app.post("/auto-apply/lane")
@login_required
def lane_save():
    d = dbm.get_db()
    f = request.form
    q = int(f["min_quality"]) if f.get("min_quality", "").isdigit() and int(f["min_quality"]) in dict(QUALITY) else 75
    sen = f.get("seniority") if f.get("seniority") in SENIORITY else ""
    wp = f.get("workplace") if f.get("workplace") in ("REMOTE", "HYBRID", "ONSITE") else ""
    vals = (f.get("name", "").strip()[:60], f.get("roles", "").strip()[:200], sen, wp, q, 1 if f.get("active") else 0)
    if f.get("id", "").isdigit():
        d.execute("UPDATE lanes SET name=?,roles=?,seniority=?,workplace=?,min_quality=?,active=? WHERE id=? AND user_id=?", (*vals, f["id"], uid()))
    elif d.execute("SELECT COUNT(*) FROM lanes WHERE user_id=?", (uid(),)).fetchone()[0] >= MAX_LANES:
        flash(f"You can have up to {MAX_LANES} lanes.", "error"); return redirect(url_for("auto_apply"))
    else:
        d.execute("INSERT INTO lanes(user_id,name,roles,seniority,workplace,min_quality,active) VALUES(?,?,?,?,?,?,?)", (uid(), *vals))
    d.commit(); flash("Lane saved.", "ok")
    return redirect(url_for("auto_apply"))


@app.post("/auto-apply/lane/delete")
@login_required
def lane_delete():
    d = dbm.get_db()
    if request.form.get("id", "").isdigit():
        d.execute("DELETE FROM lanes WHERE id=? AND user_id=?", (request.form["id"], uid())); d.commit()
    return redirect(url_for("auto_apply"))


@app.post("/auto-apply/times")
@login_required
def run_times_save():
    times = sorted({t for t in (request.form.get(f"t{i}", "").strip() for i in range(4)) if TIME.fullmatch(t)})
    d = dbm.get_db()
    d.execute("UPDATE users SET run_times=? WHERE id=?", (",".join(times) or "07:30", uid())); d.commit()
    flash("Run times saved.", "ok")
    return redirect(url_for("auto_apply"))


@app.post("/auto-apply/preview")
@login_required
def auto_preview():
    """Show which real jobs the active lanes would pick. Searches only; never applies and never spends a credit."""
    d = dbm.get_db()
    u = current_user(d)
    last = session.get("preview_at", 0)
    if time.time() - last < 60:
        flash("Please wait a minute before previewing again.", "info"); return redirect(url_for("auto_apply"))
    session["preview_at"] = time.time()
    lanes = d.execute("SELECT * FROM lanes WHERE user_id=? AND active=1 ORDER BY id", (uid(),)).fetchall()
    if not lanes:
        flash("Turn on at least one lane first.", "error"); return redirect(url_for("auto_apply"))
    out, errors = [], []
    for ln in lanes:
        who = dict(u); who["roles"] = ln["roles"] or u["roles"]; who["seniority"] = ln["seniority"] or u["seniority"]
        roles = matching.terms(who["roles"])[:1]
        try:
            if apify.is_mock():
                rows = apify.demo_jobs()
            elif not roles:
                errors.append(f"{ln['name'] or 'A lane'} needs a role."); continue
            else:
                crit = {"query": roles[0], "country": "US", "maxJobs": 4, "onlyApplicable": True}
                if who["seniority"]: crit["jobType"] = who["seniority"]
                if ln["workplace"]: crit["workplaceType"] = ln["workplace"]
                rows = apify.search_jobs(crit)
        except apify.ApifyError as e:
            errors.append(str(e)); continue
        for j in rows:
            s = matching.fit_score(who, j) if j.get("url") else None
            if s is not None and s >= ln["min_quality"]:
                out.append(dict(j, score=s, fit=matching.label(s), lane=ln["name"] or "Lane"))
    out.sort(key=lambda j: -j["score"])
    cap = u["daily_cap"] or 10
    session["preview"] = {"jobs": [{k: j.get(k) for k in ("title", "companyName", "score", "fit", "lane", "url")} for j in out[:cap]], "errors": errors[:2]}
    return redirect(url_for("auto_apply"))


# ---------- tracker ----------
STAGES = [("applied", "Applied"), ("interviewing", "Interviewing"), ("offer", "Offer"), ("rejected", "Rejected"), ("ghosted", "Ghosted")]
STAGE_KEYS = [k for k, _ in STAGES]


@app.get("/tracker")
@login_required
def tracker():
    d = dbm.get_db()
    cols = {k: [] for k in STAGE_KEYS}
    for r in d.execute("SELECT * FROM applications WHERE user_id=? AND status='submitted' ORDER BY id DESC", (uid(),)):
        cols.get(r["stage"] or "applied", cols["applied"]).append(
            {"kind": "app", "id": r["id"], "title": r["job_title"] or r["job_url"], "company": r["company"], "url": r["job_url"], "date": r["updated"][:10]})
    for r in d.execute("SELECT * FROM tracked WHERE user_id=? ORDER BY id DESC", (uid(),)):
        cols.get(r["stage"], cols["applied"]).append(
            {"kind": "manual", "id": r["id"], "title": r["title"], "company": r["company"], "url": r["url"], "date": r["created"][:10]})
    return render_template("tracker.html", cols=cols, stages=STAGES)


@app.post("/tracker/add")
@login_required
def tracker_add():
    d = dbm.get_db()
    company, title = request.form.get("company", "").strip()[:120], request.form.get("title", "").strip()[:160]
    stage = request.form.get("stage") if request.form.get("stage") in STAGE_KEYS else "applied"
    url = request.form.get("url", "").strip()[:500]
    if not company or not title:
        flash("Company and job title are required.", "error")
    else:
        d.execute("INSERT INTO tracked(user_id,company,title,url,stage) VALUES(?,?,?,?,?)",
                  (uid(), company, title, url if url.startswith("http") else "", stage))
        d.commit(); flash("Added to your tracker.", "ok")
    return redirect(url_for("tracker"))


@app.post("/tracker/move")
@login_required
def tracker_move():
    d = dbm.get_db()
    stage, kind = request.form.get("stage"), request.form.get("kind")
    if stage in STAGE_KEYS and request.form.get("id", "").isdigit():
        if kind == "app":
            d.execute("UPDATE applications SET stage=? WHERE id=? AND user_id=? AND status='submitted'", (stage, request.form["id"], uid()))
        elif kind == "manual":
            d.execute("UPDATE tracked SET stage=? WHERE id=? AND user_id=?", (stage, request.form["id"], uid()))
        d.commit()  # only changes your own tracker; the employer is never contacted
    return redirect(url_for("tracker"))


@app.post("/tracker/delete")
@login_required
def tracker_delete():
    d = dbm.get_db()
    if request.form.get("id", "").isdigit():
        d.execute("DELETE FROM tracked WHERE id=? AND user_id=?", (request.form["id"], uid())); d.commit()
    return redirect(url_for("tracker"))


# ---------- settings ----------
@app.route("/settings", methods=["GET", "POST"])
@login_required
def settings():
    d = dbm.get_db()
    if request.method == "POST":
        try: cap = min(max(1, int(request.form.get("daily_cap", 10))), 50)
        except ValueError: cap = 10
        d.execute("UPDATE users SET daily_cap=?, skip_review_ok=? WHERE id=?",
                  (cap, 1 if request.form.get("skip_review_ok") else 0, uid())); d.commit()
        flash("Settings saved.", "ok")
        return redirect(url_for("settings", s="apply"))
    sec = request.args.get("s") if request.args.get("s") in ("apply", "email", "billing", "account") else "apply"
    return render_template("settings.html", u=current_user(d), has_gmail=hasattr(apify, "gmail_status"), sec=sec, packs=PACKS)


@app.post("/settings/delete")
@login_required
def delete_account():
    """Erase the user's data here and at Tsenta (their Gmail access, inbox and application password)."""
    d = dbm.get_db()
    u = current_user(d)
    if request.form.get("confirm", "").strip().lower() != u["email"]:
        flash("Type your account email exactly to confirm.", "error"); return redirect(url_for("settings"))
    if hasattr(apify, "delete_user"):
        try:
            apify.delete_user(f"u{uid()}")
        except apify.ApifyError as e:  # do not delete only half of the data
            flash(f"Could not erase your data at our application partner: {e}. Nothing was deleted. Try again.", "error")
            return redirect(url_for("settings"))
    resume.delete(uid())
    for table in ("feed", "passes", "tracked", "applications", "ledger"):
        d.execute(f"DELETE FROM {table} WHERE user_id=?", (uid(),))
    d.execute("DELETE FROM users WHERE id=?", (uid(),)); d.commit()
    session.clear()
    flash("Your account and data were deleted.", "ok")
    return redirect(url_for("auth"))


# ---------- credits ----------
PACKS = [("Starter", 299, 25), ("Placement Pro", 699, 65), ("Career Max", 1499, 150)]  # example prices; set your own

@app.get("/credits")
@login_required
def credits():
    rows = dbm.get_db().execute("SELECT * FROM ledger WHERE user_id=? ORDER BY id DESC LIMIT 50", (uid(),)).fetchall()
    return render_template("credits.html", rows=rows, packs=PACKS)


@app.post("/credits/test")
@login_required
def credits_test():
    if not dev(): return "Not allowed", 403
    d = dbm.get_db(); add_ledger(d, uid(), 10, "dev_test_credits"); d.commit()
    return redirect(url_for("credits"))


if __name__ == "__main__":
    app.run(debug=dev(), port=5000)  # the debugger must never be on in production
