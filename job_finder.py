#!/usr/bin/env python3
"""
job_finder.py - daily shortlist of visa-friendly software roles in Europe and Canada.

Reads the public job APIs of Greenhouse, Ashby and Lever for the companies in
companies.json, keeps engineering roles in target locations, checks each
description for visa / relocation signals, scores fit against search.json (skills, years),
and remembers what it has already shown you.

Outputs (next to this file):
  jobs.csv / jobs.md   every current match, best first
  new_jobs.md          only roles seen for the first time on this run
  state/seen.json      first-seen date per job URL (keeps "new" accurate)

Jobs listed in applied.csv (url column) are left out of the lists.

Standard library only. Usage:
    python3 job_finder.py
    python3 job_finder.py --days 30 --visa-only
"""

import argparse
import csv
import html
import json
import re
import sys
import time
import urllib.error
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
from pathlib import Path

HERE = Path(__file__).parent
UA = {"User-Agent": "job-finder/1.1 (personal job search)"}
TODAY = datetime.now(timezone.utc).date().isoformat()

# ---------- filters (edit freely) ----------

TITLE_INCLUDE = re.compile(
    r"\b(software|backend|back-end|back end|full[- ]?stack|fullstack|platform|"
    r"product engineer|api|java|typescript|node|python|golang|go\b|"
    r"ml engineer|machine learning engineer|ai engineer|applied ai|"
    r"infrastructure|forward deployed)\b", re.I)
TITLE_ENGINEER = re.compile(r"\b(engineer|developer|swe|sde)\b", re.I)
TITLE_EXCLUDE = re.compile(
    r"\b(staff|principal|distinguished|director|head of|vp|manager|"
    r"intern|internship|working student|werkstudent|apprentice|new grad|"
    r"graduate|early career|android|ios|mobile|react native|embedded|firmware|"
    r"hardware|qa|test|sdet|sales|support|solutions|customer|security analyst|"
    r"site reliability|sre)\b", re.I)

EUROPE = [
    "europe", "emea", "eu", "united kingdom", "uk", "england", "london",
    "cambridge", "manchester", "edinburgh", "cardiff", "ireland", "dublin", "cork",
    "netherlands", "amsterdam", "rotterdam", "utrecht", "eindhoven", "haarlem",
    "germany", "berlin", "munich", "münchen", "hamburg", "frankfurt", "cologne",
    "köln", "stuttgart", "france", "paris", "lyon", "spain", "madrid",
    "barcelona", "portugal", "lisbon", "porto", "belgium", "brussels",
    "luxembourg", "switzerland", "zurich", "zürich", "geneva", "austria",
    "vienna", "graz", "denmark", "copenhagen", "aarhus", "sweden", "stockholm",
    "norway", "oslo", "finland", "helsinki", "estonia", "tallinn", "poland",
    "warsaw", "warszawa", "krakow", "kraków", "czech", "prague", "italy", "milan",
    "greece", "athens", "cyprus", "limassol", "slovenia", "ljubljana",
    "lithuania", "vilnius", "latvia", "riga", "romania", "bucharest",
    "hungary", "budapest", "serbia", "belgrade",
]
CANADA = [
    "canada", "toronto", "vancouver", "montreal", "montréal", "ottawa",
    "waterloo", "calgary", "edmonton", "kitchener", "halifax",
    "quebec", "québec", "ontario", "british columbia", "alberta", "manitoba",
]
# a location segment with one of these and no European/Canadian *country* is US-only
US_MARKERS = re.compile(
    r"\b(us|usa|united states|massachusetts|california|new york|ny|sf|"
    r"san francisco|seattle|texas|washington|boston|chicago|remote in us)\b", re.I)
COUNTRY_WORDS = re.compile(
    r"\b(canada|united kingdom|uk|england|ireland|netherlands|germany|france|"
    r"spain|portugal|belgium|switzerland|austria|denmark|sweden|norway|finland|"
    r"estonia|poland|italy|greece|cyprus|slovenia|lithuania|latvia|romania|"
    r"hungary|serbia|czech|luxembourg|europe|emea)\b", re.I)

VISA_RE = re.compile(
    r"visa sponsorship|sponsor(ship)? (your|a|the)? ?visa|visa support|"
    r"we (do )?sponsor visas|can sponsor visas|"
    r"relocation (package|support|assistance|budget)|we (can|will) sponsor|"
    r"blue card|highly skilled migrant|kennismigrant|skilled worker visa|"
    r"help(ing)? you relocate|relocate to", re.I)
NO_VISA_RE = re.compile(
    r"(not|unable to|cannot|can't|do not|don't) (offer|provide|support)?\s*"
    r"(visa )?sponsor|no visa sponsorship|must (already )?have (the )?right to work|"
    r"citizens? or permanent residents? only|without (the need for )?sponsorship|"
    r"does not provide relocation", re.I)
YEARS_RE = re.compile(r"(\d{1,2})\s*\+?\s*(?:-\s*\d{1,2}\s*)?years", re.I)


def load_json(path, default):
    try:
        return json.loads(Path(path).read_text(encoding="utf-8"))
    except FileNotFoundError:
        return default


PROFILE = load_json(HERE / "search.json", {})
SKILLS = [s.lower() for s in PROFILE.get("skills", [])]
MY_YEARS = float(PROFILE.get("years_experience", 0) or 0)


def region_of(location: str) -> str | None:
    segments = re.split(r"[;|/]", location)
    kept = [s for s in segments if not (US_MARKERS.search(s) and not COUNTRY_WORDS.search(s))]
    loc = " " + " ".join(kept).lower() + " "
    if any(re.search(rf"\b{re.escape(c)}\b", loc) for c in CANADA):
        return "Canada"
    if any(re.search(rf"\b{re.escape(c)}\b", loc) for c in EUROPE):
        return "Europe"
    return None


def clean(text: str) -> str:
    text = html.unescape(text or "")
    text = re.sub(r"<[^>]+>", " ", text)
    return re.sub(r"\s+", " ", text).strip()


def fit_score(title: str, text: str) -> tuple[int, str]:
    """0-100. Skill overlap plus title fit, minus a penalty for years asked above yours."""
    blob = f"{title} {text}".lower()
    hits = [s for s in SKILLS if re.search(rf"(?<![a-z]){re.escape(s)}(?![a-z])", blob)]
    score = min(60, 6 * len(hits))
    if re.search(r"backend|back-end|full[- ]?stack|platform|product engineer", title, re.I):
        score += 25
    elif re.search(r"software engineer|developer", title, re.I):
        score += 15
    asked = [int(y) for y in YEARS_RE.findall(text) if 0 < int(y) < 20]
    note = ""
    if asked and MY_YEARS:
        need = min(asked)
        note = f"asks {need}+ yrs"
        if need > MY_YEARS + 1:
            score -= min(30, int(8 * (need - MY_YEARS)))
    return max(0, min(100, score + 15)), (", ".join(hits[:6]) + (f"; {note}" if note else ""))


def get_json(url: str):
    req = urllib.request.Request(url, headers=UA)
    with urllib.request.urlopen(req, timeout=30) as r:
        return json.loads(r.read().decode("utf-8"))


# ---------- ATS adapters ----------

def from_greenhouse(slug, company):
    data = get_json(f"https://boards-api.greenhouse.io/v1/boards/{slug}/jobs?content=true")
    for j in data.get("jobs", []):
        yield {"company": company, "title": j.get("title", "").strip(),
               "location": (j.get("location") or {}).get("name", ""),
               "url": f"https://job-boards.greenhouse.io/{slug}/jobs/{j.get('id')}",
               "updated": j.get("updated_at", ""), "text": clean(j.get("content", "")),
               "ats": "greenhouse"}


def from_ashby(slug, company):
    data = get_json(f"https://api.ashbyhq.com/posting-api/job-board/{slug}?includeCompensation=true")
    for j in data.get("jobs", []):
        locs = [j.get("location", "")] + [s.get("location", "") for s in j.get("secondaryLocations") or []]
        comp = (j.get("compensation") or {}).get("compensationTierSummary", "") or ""
        yield {"company": company, "title": j.get("title", "").strip(),
               "location": "; ".join(l for l in locs if l) + (" (remote)" if j.get("isRemote") else ""),
               "url": j.get("jobUrl", ""), "updated": j.get("publishedAt", ""),
               "text": clean(j.get("descriptionPlain") or j.get("descriptionHtml", "")) + " " + comp,
               "ats": "ashby"}


def from_lever(slug, company):
    data = get_json(f"https://api.lever.co/v0/postings/{slug}?mode=json")
    for j in data:
        cats = j.get("categories") or {}
        lists = " ".join(clean(l.get("content", "")) for l in j.get("lists") or [])
        created = j.get("createdAt")
        yield {"company": company, "title": j.get("text", "").strip(),
               "location": "; ".join(cats.get("allLocations") or [cats.get("location", "")]),
               "url": j.get("hostedUrl", ""),
               "updated": datetime.fromtimestamp(created / 1000, timezone.utc).isoformat() if created else "",
               "text": clean(j.get("descriptionPlain", "")) + " " + lists + " " + clean(j.get("additionalPlain", "")),
               "ats": "lever"}


ADAPTERS = {"greenhouse": from_greenhouse, "ashby": from_ashby, "lever": from_lever}


def fetch_company(c):
    err = ""
    for _ in range(2):
        try:
            return c, list(ADAPTERS[c["ats"]](c["slug"], c["name"])), None
        except urllib.error.HTTPError as e:
            if e.code == 404:
                return c, [], "board not found (check slug)"
            err = f"HTTP {e.code}"
        except Exception as e:
            err = str(e)[:120]
        time.sleep(1.5)
    return c, [], err


def parse_date(s):
    try:
        return datetime.fromisoformat(s.replace("Z", "+00:00"))
    except Exception:
        return None


def md_table(rows):
    out = ["| Fit | Visa | Company | Title | Location | Posted | Why | Link |",
           "|---|---|---|---|---|---|---|---|"]
    for r in rows:
        out.append(f"| {r['fit']} | {r['visa']} | {r['company']} | {r['title']} | {r['location'][:60]} | "
                   f"{r['posted']} | {r['why']} | [open]({r['url']}) |")
    return "\n".join(out) + "\n"


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--companies", default=str(HERE / "companies.json"))
    ap.add_argument("--days", type=int, default=45, help="skip jobs not updated in this many days")
    ap.add_argument("--visa-only", action="store_true")
    ap.add_argument("--min-fit", type=int, default=0)
    ap.add_argument("--per-company", type=int, default=6, help="max roles per company in the lists")
    ap.add_argument("--outdir", default=str(HERE))
    args = ap.parse_args()

    outdir = Path(args.outdir)
    (outdir / "state").mkdir(parents=True, exist_ok=True)
    companies = json.loads(Path(args.companies).read_text(encoding="utf-8"))
    seen = load_json(outdir / "state" / "seen.json", {})
    applied = set()
    if (outdir / "applied.csv").exists():
        with open(outdir / "applied.csv", newline="", encoding="utf-8") as f:
            applied = {row.get("url", "").strip() for row in csv.DictReader(f)}
    cutoff = datetime.now(timezone.utc) - timedelta(days=args.days)

    rows, problems = [], []
    with ThreadPoolExecutor(max_workers=8) as pool:
        for c, jobs, err in pool.map(fetch_company, companies):
            if err:
                problems.append(f"{c['name']} ({c['ats']}/{c['slug']}): {err}")
            for j in jobs:
                t = j["title"]
                if not (TITLE_ENGINEER.search(t) and TITLE_INCLUDE.search(t)) or TITLE_EXCLUDE.search(t):
                    continue
                region = region_of(j["location"])
                if not region or j["url"] in applied:
                    continue
                d = parse_date(j["updated"])
                if d and d < cutoff:
                    continue
                visa = "no" if NO_VISA_RE.search(j["text"]) else ("yes" if VISA_RE.search(j["text"]) else "unclear")
                if visa == "no" or (args.visa_only and visa != "yes"):
                    continue
                fit, why = fit_score(t, j["text"])
                if fit < args.min_fit:
                    continue
                seen.setdefault(j["url"], TODAY)
                rows.append({"fit": fit, "visa": visa, "company": j["company"], "title": t,
                             "region": region, "location": j["location"][:120],
                             "posted": d.date().isoformat() if d else "", "why": why,
                             "first_seen": seen[j["url"]], "url": j["url"], "ats": j["ats"]})

    # best first: visa signal, then fit, then newest
    rows.sort(key=lambda r: r["posted"], reverse=True)
    rows.sort(key=lambda r: ({"yes": 0, "unclear": 1}[r["visa"]], -r["fit"]))
    # collapse the same title posted in many cities, then cap per company
    out, per, titles = [], {}, set()
    for r in rows:
        key = (r["company"], re.sub(r"\W+", " ", r["title"].lower()).strip())
        if key in titles or per.get(r["company"], 0) >= args.per_company:
            continue
        titles.add(key)
        per[r["company"]] = per.get(r["company"], 0) + 1
        out.append(r)
    new = [r for r in out if r["first_seen"] == TODAY]

    fields = ["fit", "visa", "company", "title", "region", "location", "posted",
              "first_seen", "why", "url", "ats"]
    with open(outdir / "jobs.csv", "w", newline="", encoding="utf-8") as f:
        w = csv.DictWriter(f, fieldnames=fields, extrasaction="ignore")
        w.writeheader()
        w.writerows(out)
    (outdir / "jobs.md").write_text(
        f"# Job shortlist, {TODAY}\n\n{len(out)} roles from {len(companies)} companies "
        f"({len(new)} new today). Visa = yes means the posting mentions sponsorship or relocation.\n\n"
        + md_table(out)
        + ("\n## Boards that failed\n\n" + "\n".join(f"- {p}" for p in problems) + "\n" if problems else ""),
        encoding="utf-8")
    (outdir / "new_jobs.md").write_text(
        f"# New roles, {TODAY}\n\n" + (md_table(new) if new else "No new matching roles today.\n"),
        encoding="utf-8")
    (outdir / "state" / "seen.json").write_text(json.dumps(seen, indent=0, sort_keys=True), encoding="utf-8")

    print(f"{len(out)} roles ({len(new)} new) -> jobs.md, jobs.csv, new_jobs.md")
    for p in problems:
        print("  board failed:", p, file=sys.stderr)


if __name__ == "__main__":
    main()
