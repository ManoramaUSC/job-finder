#!/usr/bin/env python3
"""
autofill.py - open a job application and fill in everything that has a known,
truthful answer. You review it and click Submit yourself.

Works with Greenhouse, Ashby and Lever forms. Answers come only from
profile.json; anything it can't answer from there (motivation questions,
consents, unknown dropdowns) is highlighted in red and listed in the terminal.

Setup (once):
    pip install playwright
    python3 -m playwright install chromium

Usage:
    python3 autofill.py                 # next best unapplied job from jobs.csv
    python3 autofill.py --next 5        # go through the top 5, one after another
    python3 autofill.py <job url>       # a specific job
"""

import argparse
import csv
import json
import re
import sys
from datetime import date
from pathlib import Path
from urllib.parse import urlparse

from playwright.sync_api import TimeoutError as PWTimeout, sync_playwright

HERE = Path(__file__).parent
P = json.loads((HERE / "profile.json").read_text(encoding="utf-8"))
RESUME = (HERE / P["resume_path"]).resolve()

COUNTRY_OF = [
    (r"netherlands|amsterdam|rotterdam|utrecht|haarlem|eindhoven", "Netherlands"),
    (r"ireland|dublin|cork", "Ireland"),
    (r"germany|berlin|munich|münchen|hamburg|cologne|köln|frankfurt", "Germany"),
    (r"united kingdom|\buk\b|england|london|cambridge|cardiff|manchester|edinburgh", "United Kingdom"),
    (r"canada|toronto|vancouver|montreal|ottawa|waterloo|calgary|ontario", "Canada"),
]


def salary_for(location: str) -> str:
    for pat, country in COUNTRY_OF:
        if re.search(pat, location, re.I):
            return P["salary"].get(country, P["salary"]["default"])
    return P["salary"]["default"]


def rules(location: str):
    """(label regex, kind, value). kind: text | choose (list of option keywords, first match wins)."""
    yes, no = ["Yes"], ["No"]
    return [
        (r"preferred (first )?name", "text", P["first_name"]),
        (r"^first name", "text", P["first_name"]),
        (r"^last name|surname|family name", "text", P["last_name"]),
        (r"^full name$|^name\*?$", "text", f'{P["first_name"]} {P["last_name"]}'),
        (r"e-?mail", "text", P["email"]),
        (r"linkedin", "text", P["linkedin"]),
        (r"github", "text", P["github"] or None),
        (r"location \(city\)|current location|^location\*?$|^city", "location", P["city"]),
        (r"us person", "choose", no),
        (r"(require|need).{0,40}sponsor|sponsorship", "choose", yes if P["needs_sponsorship"] else no),
        (r"authori[sz]ed to work|right to work|work authori[sz]ation|work permit",
         "choose", ["sponsor", "do not have", "not authori", "No"]),
        (r"relocat", "choose", yes if P["open_to_relocation"] else no),
        (r"on-?site|in-person|office|hybrid", "choose", yes if P["office_ok"] else no),
        (r"notice period", "text", P["notice_period"]),
        (r"earliest.*start|start date|when can you start|availability", "text", P["start_availability"]),
        (r"salary|compensation expectation|expected (gross|annual|compensation)", "text", salary_for(location)),
        (r"graduat", "choose_or_text", [P["graduation"]]),
        (r"college|university|school", "text", P["school"]),
        (r"how did you (hear|find|learn)|source", "choose_or_text", ["Job board", "Job Board", "Other", "Website"]),
        (r"(ever|previously).{0,30}(worked|interviewed|employed)|interviewed .* before|current .*employee",
         "choose", no),
        (r"stay(ing)? up to date|continue learning|keep learning", "text", P["learning_sources"]),
        (r"gender|race|ethnic|hispanic|latino|veteran|disab|pronoun|sexual|transgender|neurodiver|lgbt|caregiv|age\b",
         "demographic", ["decline", "don't wish", "do not wish", "prefer not", "not to say", "i don't"]),
    ]


ASK_YOU = re.compile(r"why|what attracted|appeals|tell us|describe|project|cover letter|anything else|"
                     r"additional info|motivat|interest you|proud", re.I)


def to_form_url(url: str) -> str:
    u = urlparse(url)
    if "greenhouse.io" in u.netloc:
        m = re.search(r"/([^/]+)/jobs/(\d+)", u.path)
        if m:
            return f"https://job-boards.greenhouse.io/embed/job_app?for={m.group(1)}&token={m.group(2)}"
    if "ashbyhq.com" in u.netloc and not u.path.rstrip("/").endswith("/application"):
        return url.rstrip("/") + "/application"
    if "lever.co" in u.netloc and not u.path.rstrip("/").endswith("/apply"):
        return url.rstrip("/") + "/apply"
    return url


def label_text(page, el) -> str:
    return el.evaluate("""el => {
        const id = el.id && document.querySelector(`label[for="${CSS.escape(el.id)}"]`);
        if (id) return id.innerText;
        const wrap = el.closest('label, fieldset, [class*=field], [class*=question], li, div');
        const l = wrap && (wrap.querySelector('label, legend, [class*=label]'));
        return (l ? l.innerText : (el.getAttribute('aria-label') || el.name || '')) || '';
    }""").strip()


def is_required(page, el) -> bool:
    return el.evaluate("""el => el.required || el.getAttribute('aria-required') === 'true' ||
        /\\*/.test((el.id && document.querySelector(`label[for="${CSS.escape(el.id)}"]`)||{}).innerText||'')""")


def mark(page, el, color="#e5484d"):
    el.evaluate("(el,c) => { const w = el.closest('div') || el; w.style.outline = `3px solid ${c}`; w.style.outlineOffset='3px'; }", color)


def choose(page, el, keywords) -> bool:
    """Pick the first option whose text contains a keyword. Handles <select> and combobox inputs."""
    tag = el.evaluate("e => e.tagName")
    if tag == "SELECT":
        opts = el.evaluate("e => [...e.options].map(o => o.text)")
        for k in keywords:
            for o in opts:
                if k.lower() in o.lower():
                    el.select_option(label=o)
                    return True
        return False
    el.click()
    page.wait_for_timeout(300)
    options = page.locator("[role=option]")
    for k in keywords:
        for i in range(options.count()):
            o = options.nth(i)
            if k.lower() in (o.inner_text() or "").lower():
                o.click()
                return True
    page.keyboard.press("Escape")
    return False


def choose_radio(page, group_label_el, keywords) -> bool:
    for k in keywords:
        cand = group_label_el.locator(f"label:has-text('{k}'), button:has-text('{k}')")
        if cand.count():
            cand.first.click()
            return True
    return False


def set_phone(page):
    # Greenhouse / intl-tel-input country picker sits next to the phone box.
    cc = page.locator("input#country[role=combobox], .iti__selected-flag, .iti__selected-country").first
    try:
        if cc.count():
            cc.click()
            page.keyboard.type(P["phone_country"])
            page.wait_for_timeout(300)
            opt = page.locator("[role=option]:has-text('+91'), .iti__country:has-text('India')").first
            if opt.count():
                opt.click()
    except PWTimeout:
        pass
    phone = page.locator("input[type=tel], input#phone, input[name*=phone]").first
    if phone.count():
        phone.fill(P["phone"])


def fill_form(page, location: str):
    filled, ask = [], []
    rs = rules(location)

    # resume
    file_inputs = page.locator("input[type=file]")
    if file_inputs.count():
        file_inputs.first.set_input_files(str(RESUME))
        filled.append("Resume")
        page.wait_for_timeout(1500)
    set_phone(page)

    fields = page.locator("input:not([type=hidden]):not([type=file]):not([type=submit]):not([type=tel]):not([type=radio]):not([type=checkbox]), textarea, select")
    for i in range(fields.count()):
        el = fields.nth(i)
        lab = ""
        try:
            if not el.is_visible():
                continue
            lab = re.sub(r"\s+", " ", label_text(page, el))[:160]
            if not lab or re.search(r"^search$|^phone", lab, re.I):
                continue
            current = el.evaluate("e => e.value") if el.evaluate("e => e.tagName") != "SELECT" else ""
            if current and el.get_attribute("role") != "combobox":
                continue
            role = el.get_attribute("role")
            done = False
            for pat, kind, val in rs:
                if not re.search(pat, lab, re.I):
                    continue
                if val is None:
                    break
                if kind == "text":
                    el.fill(val); done = True
                elif kind == "location":
                    el.fill(val)
                    page.wait_for_timeout(1200)
                    opt = page.locator("[role=option]").first
                    if opt.count():
                        opt.click()
                    done = True
                elif kind in ("choose", "choose_or_text"):
                    if role == "combobox" or el.evaluate("e => e.tagName") == "SELECT":
                        done = choose(page, el, val)
                    elif kind == "choose_or_text":
                        el.fill(val[0]); done = True
                elif kind == "demographic":
                    if is_required(page, el):
                        done = choose(page, el, val)
                    else:
                        done = True  # optional: leave blank on purpose
                break
            if done:
                filled.append(lab[:60])
            elif is_required(page, el) or ASK_YOU.search(lab):
                ask.append(lab[:110]); mark(page, el)
        except Exception as e:  # keep going; report the field
            ask.append(f"{lab[:80]} (error: {str(e)[:40]})")

    # radio groups (Lever / Ashby yes-no questions)
    for g in page.locator("fieldset").all():
        try:
            legend = re.sub(r"\s+", " ", g.inner_text().split("\n")[0])
            if g.locator("input[type=radio]:checked").count() or not g.locator("input[type=radio], button").count():
                continue
            for pat, kind, val in rs:
                if re.search(pat, legend, re.I) and kind in ("choose", "demographic"):
                    if choose_radio(page, g, val):
                        filled.append(legend[:60])
                    break
            else:
                ask.append(legend[:110]); mark(page, g)
        except Exception:
            pass

    # consents: never ticked for you
    for cb in page.locator("input[type=checkbox]").all():
        try:
            if cb.is_visible() and not cb.is_checked():
                lab = label_text(page, cb)
                if re.search(r"consent|privacy|acknowledge|confirm|agree|terms", lab, re.I):
                    ask.append("CONSENT (tick it yourself if you agree): " + lab[:90]); mark(page, cb, "#f5a524")
        except Exception:
            pass
    return filled, ask


def record(job):
    path = HERE / "applied.csv"
    new = not path.exists()
    with open(path, "a", newline="", encoding="utf-8") as f:
        w = csv.writer(f)
        if new:
            w.writerow(["date", "company", "title", "location", "url", "status"])
        w.writerow([date.today().isoformat(), job.get("company", ""), job.get("title", ""),
                    job.get("location", ""), job["url"], "submitted"])


def next_jobs(n):
    applied = set()
    if (HERE / "applied.csv").exists():
        with open(HERE / "applied.csv", newline="", encoding="utf-8") as f:
            applied = {r["url"] for r in csv.DictReader(f)}
    with open(HERE / "jobs.csv", newline="", encoding="utf-8") as f:
        rows = [r for r in csv.DictReader(f) if r["url"] not in applied]
    return rows[:n]


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("url", nargs="?")
    ap.add_argument("--next", type=int, default=1)
    args = ap.parse_args()
    if not RESUME.exists():
        sys.exit(f"Resume not found: {RESUME}  (set resume_path in profile.json)")
    jobs = [{"url": args.url}] if args.url else next_jobs(args.next)
    if not jobs:
        sys.exit("No unapplied jobs in jobs.csv. Run job_finder.py first.")

    with sync_playwright() as pw:
        import os
        ctx = pw.chromium.launch_persistent_context(
            str(HERE / "state" / "browser"), headless=bool(os.environ.get("AUTOFILL_HEADLESS")),
            executable_path=os.environ.get("CHROME_PATH") or None, viewport={"width": 1280, "height": 900})
        page = ctx.pages[0] if ctx.pages else ctx.new_page()
        for job in jobs:
            print(f"\n=== {job.get('company', '')} | {job.get('title', job['url'])}")
            page.goto(to_form_url(job["url"]), wait_until="domcontentloaded")
            page.wait_for_timeout(2500)
            filled, ask = fill_form(page, job.get("location", ""))
            print(f"Filled {len(filled)} fields.")
            if ask:
                print("Needs you (highlighted on the page):")
                for a in ask:
                    print("  -", a)
            ans = input("Review the page, answer the highlighted fields and click Submit yourself.\n"
                        "Submitted? [y = log it / n = skip / q = quit]: ").strip().lower()
            if ans == "y":
                record(job); print("Logged in applied.csv")
            elif ans == "q":
                break
        ctx.close()


if __name__ == "__main__":
    main()
