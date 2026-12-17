#!/usr/bin/env python3
"""Check that service pages still match the live Calendoula menu.

Calendoula is the source of truth for what the spa offers. Our pages describe
services in hand-written copy, so they can drift when a service is added,
renamed, removed, or gets a new length. This script compares the two and
lists what to update. It never edits a page.

How a page is checked
  * PAGES (below) says which Calendoula menu categories each page covers.
  * On the page, each element that describes a service carries:
        data-menu-item="<service name as on the menu, without its length>"
        data-menu-durations="60,90,120"
    Several services can share one element: separate the names with "|".
    Example: <div class="lp-card" data-menu-item="Hot Stone Massage"
                  data-menu-durations="60,90">
  * The script reports
      - services on the menu (in the page's categories) the page doesn't cover
      - data-menu-item names that are no longer on the menu
      - lengths on the menu that differ from data-menu-durations
      - lengths in data-menu-durations that the element's visible text
        doesn't mention (so the attribute and the words stay in step)

When it reports something, update the page's words and its data-menu-*
attributes together, then the matching lines in llms.txt and llms-full.txt.

Usage (from the repo root, standard library only):
  python3 _tools/check_menu.py                 # check every page in PAGES
  python3 _tools/check_menu.py --json menu.json  # use a saved API response
Exit status is 1 when anything is out of step.
"""

import argparse
import html
import json
import os
import re
import sys
import urllib.request
from html.parser import HTMLParser

API = "https://mycalendoula.com/amber-and-sage-spa/api/v1/categories/"
ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))

# page -> Calendoula category ids it covers (ids are stable; names have emoji).
# 5 Massage, 21 Lymphatic Massage, 22 Graston and Stretching.
PAGES = {
    "massage-chattanooga.html": [5, 21, 22],
}


def base_name(name):
    """'60 Minute Deep Tissue Massage' -> 'Deep Tissue Massage';
    'Graston - ... (30 minutes)' -> 'Graston - ...';
    'Myofascial Stretch Therapy (30 minutes/1 area of focus)' -> 'Myofascial Stretch Therapy'."""
    n = re.sub(r"^\s*\d+\s*(minute|min)s?\b\s*", "", name, flags=re.I)
    n = re.sub(r"\s*\([^)]*\b\d+\s*(minute|min)s?\b[^)]*\)", "", n, flags=re.I)
    return re.sub(r"\s+", " ", n).strip()


def menu_by_category(data):
    """{category id: {base name: {durations}}}"""
    out = {}
    for cat in data:
        items = out.setdefault(cat["id"], {})
        for s in cat.get("services") or []:
            items.setdefault(base_name(s["name"]), set()).add(int(s["duration"]))
    return out


class Tagged(HTMLParser):
    """Collects elements carrying data-menu-item, with their visible text."""

    VOID = {"br", "img", "hr", "input", "meta", "link", "source", "wbr"}

    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.stack, self.found = [], []

    def handle_starttag(self, tag, attrs):
        if tag in self.VOID:
            return
        a = dict(attrs)
        rec = None
        if "data-menu-item" in a:
            rec = {"names": [x.strip() for x in a["data-menu-item"].split("|") if x.strip()],
                   "durations": {int(x) for x in re.findall(r"\d+", a.get("data-menu-durations", ""))},
                   "text": [], "line": self.getpos()[0]}
            self.found.append(rec)
        self.stack.append((tag, rec))

    def handle_endtag(self, tag):
        while self.stack:
            t, _ = self.stack.pop()
            if t == tag:
                break

    def handle_data(self, data):
        for _, rec in self.stack:
            if rec is not None:
                rec["text"].append(data)


def check_page(name, cats, menu):
    problems = []
    path = os.path.join(ROOT, name)
    p = Tagged()
    p.feed(open(path, encoding="utf-8").read())
    in_scope = {}
    for c in cats:
        if c not in menu:
            problems.append(f"category {c} is no longer on the Calendoula menu (update PAGES)")
        for n, d in menu.get(c, {}).items():
            in_scope.setdefault(n, set()).update(d)

    covered = set()
    for rec in p.found:
        text = re.sub(r"\s+", " ", "".join(rec["text"]))
        menu_d = set()
        for n in rec["names"]:
            covered.add(n)
            if n not in in_scope:
                problems.append(f"line {rec['line']}: \"{n}\" is not on the menu any more (renamed or removed?)")
            else:
                menu_d |= in_scope[n]
        if menu_d and rec["durations"] != menu_d:
            problems.append(f"line {rec['line']}: {' / '.join(rec['names'])}: page says "
                            f"{fmt(rec['durations'])} min, menu has {fmt(menu_d)} min")
        for d in rec["durations"]:
            if not re.search(rf"\b{d}\b", text):
                problems.append(f"line {rec['line']}: {' / '.join(rec['names'])}: data-menu-durations has "
                                f"{d} but the text doesn't mention {d} minutes")
    for n in sorted(set(in_scope) - covered):
        problems.append(f"on the menu but not on the page: \"{n}\" ({fmt(in_scope[n])} min)")
    return problems


def fmt(ds):
    return ", ".join(str(d) for d in sorted(ds)) or "none"


def main():
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("--json", help="read the Calendoula categories response from this file")
    args = ap.parse_args()
    if args.json:
        data = json.load(open(args.json, encoding="utf-8"))
    else:
        req = urllib.request.Request(API, headers={"User-Agent": "amberandsagespa.com menu check"})
        with urllib.request.urlopen(req, timeout=20) as r:
            data = json.load(r)
    menu = menu_by_category(data)

    total = 0
    for page, cats in PAGES.items():
        problems = check_page(page, cats, menu)
        total += len(problems)
        print(f"{page}: " + ("matches the menu" if not problems else f"{len(problems)} to update"))
        for msg in problems:
            print(f"  - {html.unescape(msg)}")
    if total:
        print("Update the page text and its data-menu-* attributes together, then llms.txt and llms-full.txt.")
    sys.exit(1 if total else 0)


if __name__ == "__main__":
    main()
