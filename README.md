# job-finder

A small Python tool I built for my own job search: it watches the job boards of companies that hire internationally, ranks backend and full-stack roles by fit and visa sponsorship, updates itself daily with GitHub Actions, and pre-fills applications with Playwright (you still review and submit).

1. **job_finder.py** reads the public job APIs of Greenhouse, Ashby and Lever for the companies in
   `companies.json`, keeps matching engineering roles in Europe and Canada, checks every description
   for visa / relocation signals, scores fit against your skills, and remembers what it has shown you.
2. **GitHub Actions** runs it every morning, commits the updated shortlist, and opens an issue listing
   the new roles, so GitHub emails you when something new appears.
3. **autofill.py** opens an application in a real browser and fills in every field that has a known,
   truthful answer (from `profile.json`). You answer what's highlighted and click Submit yourself.

## Files

| File | What it is | Committed to GitHub? |
|---|---|---|
| `companies.json` | companies to watch (name, ATS, board slug) | yes |
| `search.json` | your skills and years of experience, used for the fit score | yes |
| `jobs.md` / `jobs.csv` | today's full shortlist, best first | yes (updated daily) |
| `new_jobs.md` | only roles first seen today | yes (updated daily) |
| `applied.csv` | jobs you have applied to; left out of the lists | **no** (.gitignore) |
| `state/seen.json` | first-seen date per job | yes |
| `profile.json` | your contact details and standard answers (copy `profile.example.json`) | **no** (.gitignore) |
| your resume PDF | used by autofill | **no** (.gitignore) |

## Daily search on GitHub (runs on its own)

1. Create a **private** repo on GitHub and push this folder to it.
2. That's it: `.github/workflows/daily.yml` runs every day at 02:17 UTC (07:47 India time).
   To run it right away: repo → Actions → Daily job search → Run workflow.
3. Turn on email for issues: repo → Watch → Custom → Issues.

## Run on your laptop

```bash
python3 job_finder.py               # full shortlist + new roles
python3 job_finder.py --visa-only   # only postings that mention sponsorship/relocation
python3 job_finder.py --min-fit 50  # only strong fits
```

## Autofill an application

```bash
pip install playwright
python3 -m playwright install chromium
python3 autofill.py              # next best job you haven't applied to
python3 autofill.py --next 5     # the top 5, one after another
python3 autofill.py <job url>    # one specific job
```

What it fills: name, email, phone (+91), city, LinkedIn, resume upload, school and graduation,
sponsorship (yes), US person (no), relocation and office (yes), notice period, start date,
salary by country, "how did you hear", "worked here before" (no), and how you keep learning.
Optional diversity questions are left blank; required ones get "prefer not to say".

What it never does: write motivation answers ("why us", "most interesting project"), tick consent
boxes, or click Submit. Those are highlighted on the page and listed in the terminal.
After you submit, answer `y` and it's logged in `applied.csv`.

## Add a company

Find the board slug in its careers URL:
- `job-boards.greenhouse.io/<slug>` → `"ats": "greenhouse"`
- `jobs.ashbyhq.com/<slug>` → `"ats": "ashby"`
- `jobs.lever.co/<slug>` → `"ats": "lever"`

Boards that fail are listed at the bottom of `jobs.md`.
