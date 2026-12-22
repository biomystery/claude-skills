#!/usr/bin/env python3
"""journal_lint.py: check (and safely fix) daily-journal entry format.

Checks the entry sections (default: Life / Work / Study, matched by keyword in the
"## " header) of Journals/YYYY/YYYY-WNN/YYYY-MM-DD.md notes against the convention
the log-to-journal skill writes:

  - HH:MM <emoji> text            top-level entry: bullet, time first
  - HH:MM–HH:MM <emoji> scope:    ranges use an en dash
  	- thin sub-bullet               children indented with a TAB
  newest entry first (reverse-chronological by start time)

Codes (F = auto-fixable with --fix, W = warning only):
  F no-bullet      "14:29 🏠 ..."            -> "- 14:29 🏠 ..."
  F code-time      "- `22:07`–`23:20` ..."   -> "- 22:07–23:20 ..."
  F date-in-time   "- `2026-12-01 22:07`..." -> date dropped (the note is the date)
  F time-not-first "- ⚽ 08:02 ..."          -> "- 08:02 ⚽ ..."
  F range-dash     "08:02-09:10" / "08:02 ~ 09:10" -> "08:02–09:10"
  F space-indent   child indented with spaces -> tabs (2 or 4 spaces = 1 level)
  F placeholder    empty "- " bullet in a section that has entries -> removed
  F blank-inside   blank lines between entries -> removed (one blank after header kept)
  F updated-format frontmatter "updated: 2026-12-10 16:27" -> "2026-12-10T16:27"
  W order          entry newer than the one above it (not reverse-chronological)
  W no-time        top-level entry without a leading time
  W dup-section    same section header twice

--fix never touches wording: it only repairs syntax. Entry order is only changed with
--fix --sort (newest first by start time; sub-bullets and untimed lines move with their entry).

Usage:
  journal_lint.py FILE... [--fix [--sort]] [--sections Life,Work,Study] [--json]
  journal_lint.py --vault DIR --days 7 [--fix]
"""
import argparse, datetime as dt, glob, json, os, re, sys

T = r"\d{1,2}:\d{2}"
RANGE_SEP = r"\s*(?:-|~|–|—|to)\s*"
CHILD = re.compile(r"^( +)(\S.*)$")


def entry_time(line):
    m = re.match(rf"^- ({T})", line)
    return m.group(1).zfill(5) if m else None


def fix_head(line):
    """Return (new_line, [codes]) for a top-level line in an entry section."""
    codes, s = [], line.rstrip("\n")
    if re.match(rf"^{T}\b", s):                                  # no bullet
        s, codes = "- " + s, codes + ["no-bullet"]
    if not s.startswith("- "):
        return s, codes
    body = s[2:]
    b2 = re.sub(r"`(\d{4}-\d{2}-\d{2} )?(" + T + r")`", lambda m: m.group(2), body)
    if b2 != body:
        codes.append("date-in-time" if re.search(r"`\d{4}-\d{2}-\d{2} ", body) else "code-time")
        body = b2
    m = re.match(rf"^(\d{{4}}-\d{{2}}-\d{{2}} )({T})", body)    # bare date before time
    if m:
        body, codes = body[len(m.group(1)):], codes + ["date-in-time"]
    m = re.match(rf"^([^\w\s\[`*>]{{1,3}})\s+({T}(?:{RANGE_SEP}{T})?)\s*(.*)$", body)
    if m:                                                        # emoji before time
        body, codes = f"{m.group(2)} {m.group(1)} {m.group(3)}".rstrip(), codes + ["time-not-first"]
    m = re.match(rf"^({T})(?:\s*(?:-|~|—|to)\s*|\s+–\s+)({T})\b", body)
    if m:                                                        # normalise range dash
        body, codes = f"{m.group(1)}–{m.group(2)}" + body[m.end():], codes + ["range-dash"]
    return "- " + body, codes


def is_entry_section(header, keys):
    return any(k.lower() in header.lower() for k in keys)


def lint(path, keys, fix, sort=False):
    text = open(path, encoding="utf-8").read()
    lines = text.split("\n")
    issues, out = [], []
    # frontmatter
    fm_end = 0
    if lines and lines[0] == "---":
        for i in range(1, len(lines)):
            if lines[i] == "---":
                fm_end = i; break
        for i in range(1, fm_end):
            m = re.match(r"^updated:\s*(\d{4}-\d{2}-\d{2}) (\d{2}:\d{2})\s*$", lines[i])
            if m:
                issues.append((i + 1, "F", "updated-format", lines[i]))
                lines[i] = f"updated: {m.group(1)}T{m.group(2)}"
    out = lines[: fm_end + 1] if fm_end else []
    seen, i = {}, fm_end + 1 if fm_end else 0
    section, in_entries, buf = None, False, []

    def flush():
        nonlocal buf
        if not in_entries:
            out.extend(buf); buf = []; return
        # buf = lines of one entry section (after its header)
        entries = []                    # [head, children]
        lead = []
        for ln_no, l in buf:
            if l.strip() == "":
                if entries:
                    entries.append(("BLANK", ln_no))
                else:
                    lead.append(l)
                continue
            m = CHILD.match(l)
            last = next((e for e in reversed(entries) if isinstance(e, list)), None)
            if (l.startswith("\t") or m) and last is not None:
                if m:
                    n = len(m.group(1))
                    lvl = max(1, n // 4 if n % 4 == 0 and n >= 4 else n // 2)
                    issues.append((ln_no, "F", "space-indent", l))
                    l = "\t" * lvl + m.group(2)
                last[1].append(l)
                continue
            new, codes = fix_head(l)
            for c in codes:
                issues.append((ln_no, "F", c, l))
            entries.append([new, [], ln_no])
        real = [e for e in entries if isinstance(e, list)]
        has_real = any(e[0].strip() not in ("-", "") or e[1] for e in real)
        kept = []
        for e in entries:
            if not isinstance(e, list):
                if any(isinstance(x, list) for x in entries[entries.index(e):]) and has_real:
                    issues.append((e[1], "F", "blank-inside", ""))
                    continue
                kept.append(e); continue
            if e[0].strip() == "-" and not e[1] and len(real) > 1:
                issues.append((e[2], "F", "placeholder", e[0])); continue
            kept.append(e)
        prev = None
        for e in kept:
            if not isinstance(e, list):
                continue
            t = entry_time(e[0])
            if t is None and e[0].strip() not in ("-", ""):
                issues.append((e[2], "W", "no-time", e[0]))
            if t and prev and t > prev:
                issues.append((e[2], "F" if sort else "W", "order", e[0]))
            if t:
                prev = t
        if sort:
            # group each timed entry with the untimed entries that follow it, then
            # order groups newest-first (stable); trailing blanks stay at the end
            tail = []
            while kept and not isinstance(kept[-1], list):
                tail.insert(0, kept.pop())
            groups, cur = [], None
            for e in kept:
                if isinstance(e, list) and entry_time(e[0]):
                    cur = [entry_time(e[0]), [e]]; groups.append(cur)
                elif cur is None:
                    cur = ["99:99", [e]]; groups.append(cur)
                else:
                    cur[1].append(e)
            groups.sort(key=lambda g: g[0], reverse=True)
            kept = [e for g in groups for e in g[1]] + tail
        if not lead and kept:
            lead = [""]
        out.extend(lead[:1] if lead else [])
        for e in kept:
            if isinstance(e, list):
                out.append(e[0]); out.extend(e[1])
            else:
                out.append("")
        buf = []

    while i < len(lines):
        l = lines[i]
        if l.startswith("## "):
            flush()
            key = l.strip()
            if key in seen:
                issues.append((i + 1, "W", "dup-section", l))
            seen[key] = True
            in_entries = is_entry_section(l, keys)
            out.append(l)
        else:
            if in_entries:
                buf.append((i + 1, l))
            else:
                out.append(l)
        i += 1
    flush()
    new = "\n".join(out)
    changed = fix and new != text and any(s == "F" for _, s, _, _ in issues)
    if changed:
        open(path, "w", encoding="utf-8").write(new)
    return issues, changed


def files_for(vault, days):
    today = dt.date.today()
    res = []
    for d in range(days):
        day = today - dt.timedelta(days=d)
        res += glob.glob(os.path.join(vault, "Journals", str(day.year), "*", f"{day:%Y-%m-%d}.md"))
    return sorted(res)


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("files", nargs="*")
    ap.add_argument("--vault")
    ap.add_argument("--days", type=int, default=7)
    ap.add_argument("--fix", action="store_true")
    ap.add_argument("--sort", action="store_true", help="with --fix: reorder entries newest-first")
    ap.add_argument("--sections", default="Life,Work,Study")
    ap.add_argument("--json", action="store_true")
    a = ap.parse_args()
    files = a.files or (files_for(a.vault, a.days) if a.vault else [])
    if not files:
        ap.error("give FILE... or --vault DIR")
    keys = [k.strip() for k in a.sections.split(",") if k.strip()]
    report, n_f, n_w = {}, 0, 0
    for f in files:
        issues, changed = lint(f, keys, a.fix, a.sort and a.fix)
        report[f] = {"changed": changed, "issues": [
            {"line": ln, "kind": "fix" if s == "F" else "warn", "code": c, "text": t[:90]} for ln, s, c, t in issues]}
        n_f += sum(s == "F" for _, s, _, _ in issues); n_w += sum(s == "W" for _, s, _, _ in issues)
    if a.json:
        print(json.dumps(report, ensure_ascii=False, indent=2))
    else:
        for f, r in report.items():
            if not r["issues"]:
                continue
            print(f"{os.path.basename(f)}{'  (fixed)' if r['changed'] else ''}")
            for x in r["issues"]:
                print(f"  L{x['line']:<4} {'FIX ' if x['kind']=='fix' else 'WARN'} {x['code']:<15} {x['text']}")
        print(f"\n{len(files)} file(s) | fixable: {n_f}{' (applied)' if a.fix else ' (run with --fix)'} | warnings: {n_w}")
    sys.exit(1 if (n_w or (n_f and not a.fix)) else 0)


if __name__ == "__main__":
    main()
