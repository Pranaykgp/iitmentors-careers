"""Job fit score and the cached job feed. The score is our own simple rule-based estimate from the user's
preferences (roles, places, level, pay, skills). It is not Tsenta's score and not a hiring prediction."""
import json
import re


def terms(text):
    return [t.strip().lower() for t in re.split(r"[,\n;]", text or "") if t.strip()]


def fit_score(u, job):
    """0-99 fit, or None when the job should be left out (an 'avoid' word, or sponsorship the user needs is refused)."""
    title = (job.get("title") or "").lower()
    if any(a in title for a in terms(u["avoid"])):
        return None
    if u["needs_sponsor"] == "yes" and job.get("sponsorship") == "NO_SPONSORSHIP":
        return None
    score = 25
    roles = terms(u["roles"])
    title_words = set(re.findall(r"[a-z]+", title))
    if roles:
        if any(r in title for r in roles):
            score += 40
        elif {w for r in roles for w in r.split()} & title_words:
            score += 20
    else:
        score += 10
    places = terms(u["locations"])
    where = " ".join((job.get("locations") or []) + (job.get("cities") or []) + (job.get("states") or [])).lower()
    if job.get("workplaceType") == "REMOTE" and (not places or "remote" in places):
        score += 15
    elif places and any(p in where for p in places if p != "remote"):
        score += 20
    elif not places:
        score += 10
    if u["seniority"] and job.get("jobType") == u["seniority"]:
        score += 15
    top_pay = job.get("salaryMax") or job.get("salaryMin")
    if u["salary_min"] and top_pay and job.get("salaryPeriod") == "yearly":
        score += 10 if top_pay >= u["salary_min"] else -15
    if job.get("sponsorship") == "SPONSORS" and u["needs_sponsor"] == "yes":
        score += 5
    if {s for s in terms(u["skills"]) if " " not in s} & title_words:
        score += 5
    return max(5, min(99, score))


def label(score):
    return "Excellent" if score >= 75 else "Strong" if score >= 66 else "Good" if score >= 60 else "Stretch"


def refresh_feed(d, u, provider, max_jobs=6):
    """Fetch jobs for the user's roles and cache them. Returns (count, message). Each job fetched uses search quota."""
    roles = terms(u["roles"])[:2]
    if not roles:
        return 0, "Add the roles you want in your profile to get matches."
    found = {}
    for role in roles:
        try:
            if provider.is_mock():
                rows = provider.demo_jobs()
            else:
                crit = {"query": role, "country": "US", "maxJobs": max_jobs // len(roles), "onlyApplicable": True}
                if u["seniority"]: crit["jobType"] = u["seniority"]
                if u["salary_min"]: crit["salaryMin"] = u["salary_min"]
                if u["needs_sponsor"] == "yes": crit["sponsorship"] = "SPONSORS"
                rows = provider.search_jobs(crit)
        except provider.ApifyError as e:
            d.execute("UPDATE users SET feed_at=datetime('now') WHERE id=?", (u["id"],))  # do not retry on every page load
            d.commit()
            return 0, f"Job matches are unavailable right now ({e})."
        for j in rows:
            if j.get("url"):
                s = fit_score(u, j)
                if s is not None:
                    found[j["url"]] = (j, s)
    d.execute("DELETE FROM feed WHERE user_id=?", (u["id"],))
    for url, (j, s) in found.items():
        d.execute("INSERT OR IGNORE INTO feed(user_id,url,data,score) VALUES(?,?,?,?)", (u["id"], url, json.dumps(j), s))
    d.execute("UPDATE users SET feed_at=datetime('now') WHERE id=?", (u["id"],))
    d.commit()
    return len(found), ""


def feed_for(d, u, limit=10):
    """Cached matches, best first, without jobs the user passed on or already applied to."""
    rows = d.execute(
        """SELECT url, data, score FROM feed WHERE user_id=? AND url NOT IN (SELECT url FROM passes WHERE user_id=?)
           AND url NOT IN (SELECT job_url FROM applications WHERE user_id=? AND status NOT IN ('failed','refused','rejected'))
           ORDER BY score DESC LIMIT ?""", (u["id"], u["id"], u["id"], limit)).fetchall()
    return [dict(json.loads(r["data"]), url=r["url"], score=r["score"], fit=label(r["score"])) for r in rows]
