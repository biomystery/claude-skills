#!/usr/bin/env python3
"""icloud_conflicts.py: find, classify and (optionally) clear iCloud conflict copies.

iCloud Drive names a conflict copy "<name> 2.<ext>" (or " 3", " 4", ...) next to
"<name>.<ext>". This script pairs every such copy with its original and classifies:

  IDENTICAL   byte-identical                      -> safe: trash the copy
  COPY_OLDER  every meaningful copy line is in    -> safe: trash the copy
              the original
  COPY_NEWER  every meaningful original line is   -> safe: copy replaces original
              in the copy                            (original goes to trash)
  APP_STATE   .obsidian/ cache or state file       -> safe: trash the copy (the live
              (workspace, plugin data/state)         file stays)
  DIVERGED    both sides have unique lines         -> NEEDS A HUMAN/AGENT MERGE
  BINARY      non-text and different               -> needs a decision
  LINKED      some note links to the copy's name   -> skipped: probably a real note
                                                      (e.g. "Level 2.md"), not a copy

"Meaningful" ignores blank lines, empty bullets and lines matching --ignore regexes
(defaults: frontmatter updated:/modified:, and daily-note nav/weather lines).

Default is a dry run. --apply moves files into a trash folder (never deletes) and
writes a manifest.tsv there, so every action can be undone.

Usage:
  icloud_conflicts.py <vault> [--apply] [--trash DIR] [--include-archive]
                      [--ignore REGEX ...] [--diff] [--json]
"""
import argparse, datetime as dt, json, os, re, shutil, subprocess, sys

COPY_RE = re.compile(r"^(?P<base>.*) (?P<n>\d{1,2})(?P<ext>\.[^. ]+)?$")
SKIP_DIRS = {".git", ".trash", "node_modules", ".Trash"}
DEFAULT_IGNORE = [
    r"^\s*(updated|modified|date modified)\s*:",   # frontmatter timestamps
    r"\|<<\]\].*\|>>\]\]",                         # daily-note prev/next + weather line
]
TEXT_EXT = {".md", ".txt", ".json", ".css", ".js", ".canvas", ".base", ".csv", ".yaml", ".yml"}


def is_text(path):
    if os.path.splitext(path)[1].lower() in TEXT_EXT:
        return True
    try:
        with open(path, "rb") as f:
            chunk = f.read(4096)
        chunk.decode("utf-8")
        return b"\0" not in chunk
    except Exception:
        return False


def meaningful(path, ignore):
    out = []
    with open(path, encoding="utf-8", errors="replace") as f:
        for line in f:
            s = line.rstrip("\n").rstrip()
            t = s.strip()
            if t in ("", "-", "- [ ]", "*") or any(r.search(s) for r in ignore):
                continue
            out.append(t)
    return out


def find_original(dirpath, fname):
    m = COPY_RE.match(fname)
    if not m:
        return None
    base, ext = m.group("base"), m.group("ext") or ""
    cands = [base + ext]
    if ext and base.endswith(ext):          # "data.json 2.json" -> "data.json"
        cands.append(base)
    for c in cands:
        p = os.path.join(dirpath, c)
        if os.path.isfile(p):
            return p
    return None


def linked_stems(vault, stems):
    """Return the subset of stems that appear as [[stem]] / [[path/stem]] in any note."""
    if not stems:
        return set()
    pats = {s: re.compile(r"\[\[(?:[^\]|#]*/)?" + re.escape(s) + r"(?:\.md)?(?:[|#\]])") for s in stems}
    hit = set()
    for root, dirs, files in os.walk(vault):
        dirs[:] = [d for d in dirs if d not in SKIP_DIRS]
        for fn in files:
            if not fn.endswith(".md"):
                continue
            try:
                txt = open(os.path.join(root, fn), encoding="utf-8", errors="ignore").read()
            except OSError:
                continue
            for s, p in pats.items():
                if s not in hit and p.search(txt):
                    hit.add(s)
    return hit


def classify(copy, orig, ignore):
    rel_parts = copy.split(os.sep)
    if ".obsidian" in rel_parts:
        return "APP_STATE", [], []
    with open(copy, "rb") as a, open(orig, "rb") as b:
        if a.read() == b.read():
            return "IDENTICAL", [], []
    if not (is_text(copy) and is_text(orig)):
        return "BINARY", [], []
    c, o = meaningful(copy, ignore), meaningful(orig, ignore)
    so, sc = set(o), set(c)
    only_copy = [l for l in c if l not in so]
    only_orig = [l for l in o if l not in sc]
    # a template field filled in on one side ("MITs:" vs "MITs: 1) ...") is not a conflict
    filled = lambda short, longs: any(x.startswith(short) and len(x) > len(short) for x in longs)
    only_copy, only_orig = ([l for l in only_copy if not filled(l, only_orig)],
                            [l for l in only_orig if not filled(l, only_copy)])
    if not only_copy:
        return "COPY_OLDER", only_copy, only_orig
    if not only_orig:
        return "COPY_NEWER", only_copy, only_orig
    return "DIVERGED", only_copy, only_orig


def free_path(path):
    """path, or "path.1", "path.2", ... so an earlier trashed version is never overwritten."""
    p, n = path, 0
    while os.path.exists(p):
        n += 1
        p = f"{path}.{n}"
    return p


def icloud_status():
    if sys.platform != "darwin" or not shutil.which("brctl"):
        return None
    try:
        out = subprocess.run(["brctl", "status"], capture_output=True, text=True, timeout=20).stdout
    except Exception:
        return None
    return "caught-up" if "caught-up" in out else ("not caught up: " + out.strip()[:300])


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("vault")
    ap.add_argument("--apply", action="store_true", help="move safe copies to the trash folder")
    ap.add_argument("--trash", help="trash folder (default ~/.Trash/icloud-conflicts-<vault>-<stamp>)")
    ap.add_argument("--include-archive", action="store_true", help="also scan folders named _archive")
    ap.add_argument("--ignore", action="append", default=[], help="extra regex for lines to ignore")
    ap.add_argument("--diff", action="store_true", help="print unique lines for DIVERGED pairs")
    ap.add_argument("--json", action="store_true")
    a = ap.parse_args()

    vault = os.path.abspath(os.path.expanduser(a.vault))
    ignore = [re.compile(r) for r in DEFAULT_IGNORE + a.ignore]

    pairs, placeholders = [], 0
    for root, dirs, files in os.walk(vault):
        dirs[:] = [d for d in dirs if d not in SKIP_DIRS and (a.include_archive or d != "_archive")]
        for fn in files:
            if fn.endswith(".icloud") and fn.startswith("."):
                placeholders += 1
                continue
            orig = find_original(root, fn)
            if orig:
                pairs.append((os.path.join(root, fn), orig))

    stems = {os.path.splitext(os.path.basename(c))[0] for c, _ in pairs if c.endswith(".md")}
    linked = linked_stems(vault, stems)

    results = []
    for copy, orig in sorted(pairs):
        stem = os.path.splitext(os.path.basename(copy))[0]
        if copy.endswith(".md") and stem in linked:
            kind, oc, oo = "LINKED", [], []
        else:
            kind, oc, oo = classify(copy, orig, ignore)
        results.append({"kind": kind, "copy": os.path.relpath(copy, vault),
                        "original": os.path.relpath(orig, vault),
                        "only_in_copy": oc, "only_in_original": oo})

    status = icloud_status()
    safe = {"IDENTICAL", "COPY_OLDER", "APP_STATE", "COPY_NEWER"}
    moved = []
    if a.apply and any(r["kind"] in safe for r in results):
        stamp = dt.datetime.now().strftime("%Y%m%d-%H%M%S")
        trash = os.path.expanduser(a.trash or f"~/.Trash/icloud-conflicts-{os.path.basename(vault)}-{stamp}")
        os.makedirs(trash, exist_ok=True)
        with open(os.path.join(trash, "manifest.tsv"), "a", encoding="utf-8") as man:
            for r in results:
                if r["kind"] not in safe:
                    continue
                src_c, src_o = os.path.join(vault, r["copy"]), os.path.join(vault, r["original"])
                # an earlier copy ("Note 2") may have just replaced the original, so the kind of
                # the next one ("Note 3") has to be worked out again before touching it
                r["kind"], r["only_in_copy"], r["only_in_original"] = classify(src_c, src_o, ignore)
                if r["kind"] not in safe:
                    continue
                if r["kind"] == "COPY_NEWER":
                    # keep the newer content under the original name; trash the old original
                    dst = free_path(os.path.join(trash, r["original"]))
                    os.makedirs(os.path.dirname(dst), exist_ok=True)
                    shutil.copy2(src_o, dst)
                    shutil.copy2(src_c, src_o)
                    os.remove(src_c)
                    man.write(f"{r['kind']}\treplaced original with copy\t{r['original']}\t{r['copy']}\n")
                else:
                    dst = free_path(os.path.join(trash, r["copy"]))
                    os.makedirs(os.path.dirname(dst), exist_ok=True)
                    shutil.move(src_c, dst)
                    man.write(f"{r['kind']}\ttrashed copy\t{r['copy']}\t{r['original']}\n")
                moved.append(r["copy"])
        print(f"trash: {trash}", file=sys.stderr)

    if a.json:
        print(json.dumps({"vault": vault, "icloud": status, "placeholders": placeholders,
                          "applied": a.apply, "moved": moved, "results": results},
                         ensure_ascii=False, indent=2))
        return
    print(f"vault: {vault}")
    print(f"icloud: {status or 'n/a'} | undownloaded placeholders: {placeholders}")
    if not results:
        print("no conflict copies found")
        return
    for r in results:
        act = ("MOVED " if r["copy"] in moved else "") if a.apply else ""
        print(f"{r['kind']:<11} {act}{r['copy']}  <->  {r['original']}")
        if a.diff and r["kind"] == "DIVERGED":
            for l in r["only_in_copy"]:
                print(f"    copy only: {l}")
            for l in r["only_in_original"]:
                print(f"    orig only: {l}")
    todo = [r for r in results if r["kind"] in ("DIVERGED", "BINARY")]
    print(f"\n{len(results)} pairs | safe: {sum(r['kind'] in safe for r in results)} | "
          f"needs merge/decision: {len(todo)} | linked (skipped): {sum(r['kind']=='LINKED' for r in results)}"
          + ("" if a.apply else " | dry run: add --apply to clear safe ones"))


if __name__ == "__main__":
    main()
