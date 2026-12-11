#!/usr/bin/env python3
"""Copy the spa's business hours from Calendoula into the static site.

Calendoula is the source of truth for hours. Its widget already shows live hours
to visitors, but search engines and AI assistants that don't run JavaScript only
see what is written in the HTML. This script writes the current hours into:

  * every JSON-LD "openingHoursSpecification" (and "specialOpeningHoursSpecification"
    for upcoming holiday hours Calendoula knows about)
  * the static fallback between <!--calendoula-hours--> and <!--/calendoula-hours-->
    inside data-calendoula-hours="block" elements (the widget swaps in live hours)
  * the hours sentences in page copy, FAQ answers, llms.txt and llms-full.txt

The sentences are found by rebuilding them from the hours currently in
index.html's schema, so they only update if they use one of the PHRASES below.
Any other line that looks like a statement of hours is listed as a warning.

Usage (from the repo root, standard library only):
  python3 _tools/sync_hours.py           # fetch hours and rewrite files
  python3 _tools/sync_hours.py --check   # exit 1 if any file would change
  python3 _tools/sync_hours.py --json saved.json   # use a saved API response
"""

import argparse
import datetime as dt
import glob
import html
import json
import os
import re
import sys
import urllib.request

API = "https://mycalendoula.com/amber-and-sage-spa/api/v1/business-hours/public/"
ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SOURCE_PAGE = "index.html"  # whose schema holds the hours the site currently states
SKIP = {"index-old.html"}

DAYS = ["Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday", "Sunday"]
DAYS_SHORT = ["Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun"]
MONTHS_SHORT = ["Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec"]


# ---------------------------------------------------------------- hours model
# A week is a tuple of 7 entries (Monday first); each entry is a tuple of
# (opens, closes) "HH:MM" pairs, empty when closed that day.

def week_from_api(data):
    week = [None] * 7
    for group in data["weekly"]:
        ranges = () if group.get("closed") else tuple(tuple(r) for r in group["ranges"])
        for d in group["days"]:  # Calendoula numbers days Monday=0 .. Sunday=6
            week[d] = ranges
    for day in data.get("days", []):  # cross-check the numbering against real dates
        if day.get("source") == "weekly":
            wd = dt.date.fromisoformat(day["date"]).weekday()
            got = () if day.get("closed") else tuple(tuple(r) for r in day["ranges"])
            if week[wd] is not None and week[wd] != got:
                sys.exit(f"Calendoula weekly hours disagree with {day['date']}; not syncing.")
    return tuple(r if r is not None else () for r in week)


def specials_from_api(data, today):
    out = []
    for s in data.get("special", []):
        if s["date"] < today.isoformat():
            continue
        ranges = () if s.get("closed") else tuple(tuple(r) for r in s["ranges"])
        out.append((s["date"], ranges, s.get("label") or ""))
    return sorted(out)


def week_from_schema(text):
    m = re.search(r'"openingHoursSpecification"\s*:\s*\[', text)
    if not m:
        sys.exit(f"No openingHoursSpecification in {SOURCE_PAGE}; can't tell what the site says now.")
    end = match_bracket(text, m.end() - 1)
    specs = json.loads(text[m.end() - 1:end + 1])
    week = [[] for _ in range(7)]
    for spec in specs:
        days = spec["dayOfWeek"]
        for name in [days] if isinstance(days, str) else days:
            week[DAYS.index(name.rsplit("/", 1)[-1])].append((spec["opens"], spec["closes"]))
    return tuple(tuple(sorted(d)) for d in week)


# ---------------------------------------------------------------- wording

def t12(hm):
    h, m = (int(x) for x in hm.split(":"))
    suffix = "pm" if h >= 12 else "am"
    h = h % 12 or 12
    return f"{h}:{m:02d}{suffix}" if m else f"{h}{suffix}"


def runs(week):
    """Consecutive days with identical hours: [(first, last, ranges)]."""
    out = []
    for i, r in enumerate(week):
        if out and out[-1][2] == r:
            out[-1][1] = i
        else:
            out.append([i, i, r])
    return out


def span(first, last, joiner, short=False):
    names = DAYS_SHORT if short else DAYS
    return names[first] if first == last else f"{names[first]}{joiner}{names[last]}"


def phrase_list(week):
    """Monday–Saturday 9am–7pm, Sunday 10am–7pm"""
    parts = []
    for a, b, r in runs(week):
        times = ", ".join(f"{t12(o)}–{t12(c)}" for o, c in r) if r else "closed"
        parts.append(f"{span(a, b, '–')} {times}")
    return ", ".join(parts)


def phrase_sentences(week):
    """Monday through Saturday, 9am to 7pm. Sunday, 10am to 7pm."""
    rs = runs(week)
    if len(rs) == 1 and rs[0][2]:
        return "Seven days a week, " + " and ".join(f"{t12(o)} to {t12(c)}" for o, c in rs[0][2]) + "."
    out = []
    for a, b, r in rs:
        times = " and ".join(f"{t12(o)} to {t12(c)}" for o, c in r) if r else "closed"
        out.append(f"{span(a, b, ' through ')}, {times}.")
    return " ".join(out)


def phrase_sunday(week):
    """Answer to "Are you open on Sundays?" """
    r = week[6]
    if not r:
        return "No. We're closed on Sundays"
    return "Yes. Sunday hours are " + " and ".join(f"{t12(o)} to {t12(c)}" for o, c in r)


PHRASES = [phrase_list, phrase_sentences, phrase_sunday]


def encodings(s):
    """The ways a phrase can be written in our files (raw text, and HTML entities)."""
    forms = {s, s.replace("–", "&ndash;").replace("'", "&rsquo;"), s.replace("'", "’")}
    forms.add(s.replace("–", "&ndash;"))
    return forms


def encode_like(old_form, new):
    if "&ndash;" in old_form or "&rsquo;" in old_form:
        return new.replace("–", "&ndash;").replace("'", "&rsquo;")
    if "’" in old_form:
        return new.replace("'", "’")
    return new


# ---------------------------------------------------------------- schema

def match_bracket(text, start):
    """Index of the bracket closing text[start] ('[' or '{'), skipping JSON strings."""
    pairs = {"[": "]", "{": "}"}
    stack, i, in_str = [], start, False
    while i < len(text):
        c = text[i]
        if in_str:
            if c == "\\":
                i += 1
            elif c == '"':
                in_str = False
        elif c == '"':
            in_str = True
        elif c in pairs:
            stack.append(pairs[c])
        elif c in "]}":
            if stack.pop() != c:
                raise ValueError("unbalanced JSON")
            if not stack:
                return i
        i += 1
    raise ValueError("unterminated JSON")


def spec_lines(week, specials, indent):
    item = indent + "    "
    groups = {}
    for i, r in enumerate(week):
        for o, c in r:
            groups.setdefault((o, c), []).append(DAYS[i])
    lines = []
    for (o, c), days in sorted(groups.items(), key=lambda kv: DAYS.index(kv[1][0])):
        dow = json.dumps(days[0]) if len(days) == 1 else "[" + ",".join(json.dumps(d) for d in days) + "]"
        lines.append(f'{item}{{ "@type": "OpeningHoursSpecification", "dayOfWeek": {dow}, "opens": "{o}", "closes": "{c}" }}')
    out = '"openingHoursSpecification": [\n' + ",\n".join(lines) + f"\n{indent}]"
    if specials:
        sl = []
        for date, ranges, label in specials:
            for o, c in ranges or [("00:00", "00:00")]:  # 00:00-00:00 = closed all day
                name = f'"name": {json.dumps(label)}, ' if label else ""
                sl.append(f'{item}{{ "@type": "OpeningHoursSpecification", {name}"validFrom": "{date}", '
                          f'"validThrough": "{date}", "opens": "{o}", "closes": "{c}" }}')
        out += f',\n{indent}"specialOpeningHoursSpecification": [\n' + ",\n".join(sl) + f"\n{indent}]"
    return out


def rewrite_schema(text, week, specials):
    # Drop any existing special-hours array first; it is re-added after the weekly one.
    while True:
        m = re.search(r',\s*"specialOpeningHoursSpecification"\s*:\s*\[', text)
        if not m:
            break
        text = text[:m.start()] + text[match_bracket(text, m.end() - 1) + 1:]
    out, pos = [], 0
    for m in re.finditer(r'"openingHoursSpecification"\s*:\s*\[', text):
        if m.start() < pos:
            continue
        line_start = text.rfind("\n", 0, m.start()) + 1
        indent = re.match(r"[ \t]*", text[line_start:]).group(0)
        end = match_bracket(text, m.end() - 1)
        out.append(text[pos:m.start()])
        out.append(spec_lines(week, specials, indent))
        pos = end + 1
    out.append(text[pos:])
    return "".join(out)


# ---------------------------------------------------------------- static fallback block

FALLBACK = re.compile(r"(<[^>]*data-calendoula-hours=\"block\"[^>]*>)(\s*)<!--calendoula-hours-->.*?<!--/calendoula-hours-->", re.S)


def attr(tag, name):
    m = re.search(rf'\s{name}="([^"]*)"', tag)
    return None if m is None else html.unescape(m.group(1))


def fallback_html(tag, week, specials):
    """Same markup Calendoula's widget renders (blockMarkup), so the swap is seamless."""
    esc = html.escape
    title = attr(tag, "data-title")
    title = "Hours" if title is None else title
    note = attr(tag, "data-note") or ""
    rows = "".join(
        f'<div class="pp-hours-row"><span class="pp-hours-days">{esc(span(a, b, "–", short=True))}:</span> '
        f'<span class="pp-hours-times">{esc(", ".join(f"{t12(o)}–{t12(c)}" for o, c in r) if r else "Closed")}</span></div>'
        for a, b, r in runs(week)
        if not (r == () and " data-hide-closed" in tag))
    special = ""
    if specials and " data-no-special" not in tag:
        srows = []
        for date, ranges, label in specials:
            d = dt.date.fromisoformat(date)
            when = f"{DAYS_SHORT[d.weekday()]}, {MONTHS_SHORT[d.month - 1]} {d.day}"
            times = ", ".join(f"{t12(o)}–{t12(c)}" for o, c in ranges) if ranges else "Closed"
            srows.append(f'<div class="pp-hours-row"><span class="pp-hours-days">{esc(when)}:</span> '
                         f'<span class="pp-hours-times">{esc(times)}{esc(f" ({label})") if label else ""}</span></div>')
        special = f'<div class="pp-hours-special">{"".join(srows)}</div>'
    return ('<div class="pp-hours-block">'
            + (f'<div class="pp-hours-title">{esc(title)}</div>' if title else "")
            + f'<div class="pp-hours-week">{rows}</div>' + special
            + (f'<div class="pp-hours-note">{esc(note)}</div>' if note else "")
            + "</div>")


def rewrite_fallbacks(text, week, specials):
    return FALLBACK.sub(lambda m: f"{m.group(1)}{m.group(2)}<!--calendoula-hours-->"
                        f"{fallback_html(m.group(1), week, specials)}<!--/calendoula-hours-->", text)


# ---------------------------------------------------------------- driver

HOURISH = re.compile(r"\b(1[0-2]|[1-9])(:[0-5]\d)?\s?(am|pm)\b", re.I)
DAYISH = re.compile(r"\b(Mon|Tue|Wed|Thu|Fri|Sat|Sun)[a-z]*\b|\bdaily\b|seven days", re.I)


def site_files():
    files = sorted(glob.glob(os.path.join(ROOT, "*.html"))) + [os.path.join(ROOT, f) for f in ("llms.txt", "llms-full.txt")]
    return [f for f in files if os.path.basename(f) not in SKIP and os.path.exists(f)]


def main():
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("--check", action="store_true", help="report files that are out of date; change nothing")
    ap.add_argument("--json", help="read the Calendoula response from this file instead of fetching it")
    args = ap.parse_args()

    if args.json:
        data = json.load(open(args.json, encoding="utf-8"))
    else:
        req = urllib.request.Request(API, headers={"User-Agent": "amberandsagespa.com hours sync"})
        with urllib.request.urlopen(req, timeout=20) as r:
            data = json.load(r)

    today = dt.date.fromisoformat(data.get("today") or dt.date.today().isoformat())
    new_week = week_from_api(data)
    specials = specials_from_api(data, today)
    old_week = week_from_schema(open(os.path.join(ROOT, SOURCE_PAGE), encoding="utf-8").read())

    swaps = []  # (old form, new form)
    for fn in PHRASES:
        old, new = fn(old_week), fn(new_week)
        if old != new:
            for form in encodings(old):
                swaps.append((form, encode_like(form, new)))
    current = set()
    for fn in PHRASES:
        current |= encodings(fn(new_week))

    changed, warnings = [], []
    for path in site_files():
        name = os.path.relpath(path, ROOT)
        text = open(path, encoding="utf-8").read()
        new = text
        for old, rep in swaps:
            new = new.replace(old, rep)
        if path.endswith(".html"):
            new = rewrite_schema(new, new_week, specials)
            new = rewrite_fallbacks(new, new_week, specials)
        if new != text:
            changed.append(name)
            if not args.check:
                open(path, "w", encoding="utf-8").write(new)
        # Anything else that reads like a statement of hours, for a human to check.
        for n, line in enumerate(new.split("\n"), 1):
            if '"opens"' in line or "pp-hours" in line or not (HOURISH.search(line) and DAYISH.search(line)):
                continue
            plain = html.unescape(re.sub(r"<[^>]+>", "", line))
            if not any(html.unescape(c) in plain for c in current):
                warnings.append(f"  {name}:{n}: {plain.strip()[:140]}")

    label = "out of date" if args.check else "updated"
    print(f"Calendoula hours: {phrase_list(new_week)}"
          + (f"; special: {', '.join(d for d, _, _ in specials)}" if specials else ""))
    print(f"{len(changed)} file(s) {label}" + (": " + ", ".join(changed) if changed else ""))
    if warnings:
        print("Lines that mention hours but don't match Calendoula's (check by hand):")
        print("\n".join(warnings))
    sys.exit(1 if args.check and changed else 0)


if __name__ == "__main__":
    main()
