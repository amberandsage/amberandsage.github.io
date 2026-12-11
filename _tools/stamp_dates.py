#!/usr/bin/env python3
"""Keep each page's "last updated" dates accurate and in step.

A page's date lives in up to three places:
  * the visible line      Last updated: December 11, 2026
  * its JSON-LD           "dateModified": "2026-12-11"   (Article pages)
  * sitemap.xml           <lastmod>2026-12-11</lastmod>

Search engines stop trusting dates that don't match real changes, so only stamp
a page when its content actually changed. If only links or structured data
changed (readers see no difference), use --sitemap-only: Google counts those
changes for <lastmod>, but the visible date should stay put.

Usage (from the repo root, standard library only):
  python3 _tools/stamp_dates.py page.html ...                # today, all three places
  python3 _tools/stamp_dates.py --sitemap-only page.html ... # today, sitemap only
  python3 _tools/stamp_dates.py --date 2026-12-11 page.html  # a specific date
  python3 _tools/stamp_dates.py --from-git origin/main       # every page: its last commit at that ref
  python3 _tools/stamp_dates.py --check                      # list pages whose dates disagree
"""

import argparse
import datetime as dt
import os
import re
import subprocess
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SITE = "https://amberandsagespa.com/"
SITEMAP = os.path.join(ROOT, "sitemap.xml")
VISIBLE = re.compile(r"Last updated: ([A-Z][a-z]+ \d{1,2}, \d{4})")
MODIFIED = re.compile(r'"dateModified":\s*"(\d{4}-\d{2}-\d{2})"')
MONTHS = ["January", "February", "March", "April", "May", "June", "July",
          "August", "September", "October", "November", "December"]


def pretty(d):
    return f"{MONTHS[d.month - 1]} {d.day}, {d.year}"


def parse_pretty(s):
    month, day, year = re.match(r"([A-Z][a-z]+) (\d{1,2}), (\d{4})", s).groups()
    return dt.date(int(year), MONTHS.index(month) + 1, int(day))


def sitemap_pages(xml):
    """{file name: lastmod} for every <url> in the sitemap."""
    out = {}
    for loc, mod in re.findall(r"<loc>([^<]+)</loc>\s*<lastmod>([^<]+)</lastmod>", xml):
        name = loc[len(SITE):] if loc.startswith(SITE) else None
        if name is not None:
            out[name or "index.html"] = mod
    return out


def loc_for(name):
    return SITE if name == "index.html" else SITE + name


def stamp(name, date, sitemap_only, xml):
    path = os.path.join(ROOT, name)
    if not sitemap_only:
        text = open(path, encoding="utf-8").read()
        new = VISIBLE.sub(f"Last updated: {pretty(date)}", text)
        new = MODIFIED.sub(f'"dateModified": "{date.isoformat()}"', new)
        if new != text:
            open(path, "w", encoding="utf-8").write(new)
    pat = re.compile(r"(<loc>" + re.escape(loc_for(name)) + r"</loc>\s*<lastmod>)[^<]+(</lastmod>)")
    if not pat.search(xml):
        print(f"  {name} is not in sitemap.xml")
        return xml
    return pat.sub(lambda m: f"{m.group(1)}{date.isoformat()}{m.group(2)}", xml)


def git_date(ref, name):
    out = subprocess.run(["git", "log", "-1", "--format=%cs", ref, "--", name],
                         cwd=ROOT, capture_output=True, text=True, check=True).stdout.strip()
    return dt.date.fromisoformat(out) if out else None


def check(xml):
    problems = []
    for name, lastmod in sitemap_pages(xml).items():
        path = os.path.join(ROOT, name)
        if not os.path.exists(path):
            problems.append(f"{name}: in sitemap.xml but the file is missing")
            continue
        text = open(path, encoding="utf-8").read()
        vis = {parse_pretty(v) for v in VISIBLE.findall(text)}
        mod = {dt.date.fromisoformat(v) for v in MODIFIED.findall(text)}
        page_dates = vis | mod
        if len(page_dates) > 1:
            problems.append(f"{name}: visible date and dateModified disagree ({', '.join(sorted(map(str, page_dates)))})")
        if page_dates and dt.date.fromisoformat(lastmod) < max(page_dates):
            problems.append(f"{name}: sitemap lastmod {lastmod} is older than the page's own date {max(page_dates)}")
    return problems


def main():
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("pages", nargs="*", help="page files to stamp")
    ap.add_argument("--date", type=dt.date.fromisoformat, default=dt.date.today())
    ap.add_argument("--sitemap-only", action="store_true", help="only update sitemap.xml <lastmod>")
    ap.add_argument("--from-git", metavar="REF", help="date every sitemap page by its last commit at REF")
    ap.add_argument("--check", action="store_true", help="report pages whose dates disagree")
    args = ap.parse_args()

    xml = open(SITEMAP, encoding="utf-8").read()
    if args.check:
        problems = check(xml)
        print("\n".join(problems) if problems else "All page dates agree with sitemap.xml.")
        sys.exit(1 if problems else 0)

    if args.from_git:
        for name in sitemap_pages(xml):
            d = git_date(args.from_git, name)
            if d:
                xml = stamp(name, d, args.sitemap_only, xml)
    for name in args.pages:
        name = os.path.relpath(os.path.abspath(name), ROOT)
        xml = stamp(name, args.date, args.sitemap_only, xml)
    open(SITEMAP, "w", encoding="utf-8").write(xml)
    print("Dates updated. Run with --check to confirm they agree.")


if __name__ == "__main__":
    main()
