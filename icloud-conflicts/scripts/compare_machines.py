#!/usr/bin/env python3
"""compare_machines.py: detect silent iCloud divergence between this Mac and another one.

A per-machine conflict scan cannot see the worst failure: one Mac's iCloud daemon
(`bird`) stalls, keeps reporting "caught-up", and the two copies of the folder drift
apart with no " 2" files anywhere. This script:

  1. hashes every file of the folder here and on the remote Mac (over ssh), and lists
     files only here / only there / different;
  2. reads `brctl status <container>` on both Macs and flags stuck work: apply jobs
     with many attempts, pending-scan items older than --stale-hours, uploads waiting.

Read-only: it changes nothing on either machine. Exit code 0 = in sync, 1 = drift or
stuck queue found, 2 = could not check.

Usage:
  compare_machines.py --ssh "ssh -i ~/.ssh/key user@host" [--folder PATH]
                      [--remote-folder PATH] [--container iCloud.md.obsidian]
                      [--stale-hours 6] [--max-attempts 10] [--json]

--folder defaults to the current directory; --remote-folder defaults to the same path
relative to the home directory (iCloud paths are identical across Macs).
"""
import argparse, json, os, re, shlex, subprocess, sys

# runs on both machines; kept Python 3.8 compatible (older macOS ships 3.8/3.9)
MANIFEST = r'''
import hashlib, json, os, sys
root = os.path.expanduser(sys.argv[1])
skip_dirs = {".git", "node_modules", ".Trash"}
out = {}
for r, ds, fs in os.walk(root):
    ds[:] = [d for d in ds if d not in skip_dirs]
    for f in fs:
        p = os.path.join(r, f); rel = os.path.relpath(p, root)
        try:
            st = os.lstat(p)
            if os.path.islink(p):
                out[rel] = ["LINK", 0, st.st_mtime]; continue
            if f.startswith(".") and f.endswith(".icloud"):
                out[rel] = ["PLACEHOLDER", st.st_size, st.st_mtime]; continue
            if st.st_flags & 0x40000000:          # SF_DATALESS: listed but no local content
                out[rel] = ["DATALESS", st.st_size, st.st_mtime]; continue
            h = hashlib.sha1()
            with open(p, "rb") as fh:
                for chunk in iter(lambda: fh.read(1 << 20), b""):
                    h.update(chunk)
            out[rel] = [h.hexdigest(), st.st_size, st.st_mtime]
        except Exception as e:
            out[rel] = ["ERR " + str(e)[:80], 0, 0]
json.dump(out, sys.stdout)
'''

# per-machine noise: UI state, Finder metadata, Office lock files, symlinks
IGNORE = re.compile(r"(^|/)(\.DS_Store|~\$[^/]*|workspace(-mobile)?\.json)$|^\.agents/")
ANSI = re.compile(r"\x1b\[[0-9;]*m")


def run(cmd, stdin=None, timeout=900):
    p = subprocess.run(cmd, input=stdin, capture_output=True, text=True, timeout=timeout)
    return p.returncode, p.stdout, p.stderr


def manifest(ssh, folder):
    cmd = (ssh + ["python3", "-", shlex.quote(folder)]) if ssh else [sys.executable, "-", folder]
    rc, out, err = run(cmd, stdin=MANIFEST)
    if rc != 0:
        raise RuntimeError(f"manifest failed ({'remote' if ssh else 'local'}): {err.strip()[-300:]}")
    return json.loads(out)


def parse_age(s):
    m = re.match(r"([\d.]+)(ms|s|m|h|d)", s)
    if not m:
        return 0.0
    v, u = float(m.group(1)), m.group(2)
    return v * {"ms": 1 / 3.6e6, "s": 1 / 3600, "m": 1 / 60, "h": 1, "d": 24}[u]


def queue(ssh, container, stale_h, max_att):
    cmd = (ssh if ssh else []) + ["brctl", "status", container]
    try:
        rc, out, err = run(cmd, timeout=60)
    except Exception as e:
        return {"error": str(e)}
    text = ANSI.sub("", out + err)
    if "brctl" in err and not out:
        return {"error": err.strip()[:200]}
    stuck, where = [], "/"
    for line in text.splitlines():
        u = re.match(r"\s+Under (.*)$", line)
        if u:
            where = u.group(1); continue
        a = re.search(r"apply\{\[ ([a-z-]+) attempts:(\d+) last:(\S+) ago", line)
        if a:
            state, att, age = a.group(1), int(a.group(2)), parse_age(a.group(3))
            if att >= max_att or (state == "pending-scan" and age >= stale_h):
                stuck.append({"where": where, "state": state, "attempts": att, "last_h": round(age, 1)})
    return {
        "caught_up_claimed": "caught-up" in text,
        "stuck_apply": stuck,
        "pending_upload": len(re.findall(r"pending-sync-up", text)),
    }


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--ssh", required=True, help='ssh command for the other Mac, e.g. "ssh -i ~/.ssh/k user@host"')
    ap.add_argument("--folder", default=os.getcwd())
    ap.add_argument("--remote-folder")
    ap.add_argument("--container", default="iCloud.md.obsidian")
    ap.add_argument("--stale-hours", type=float, default=6)
    ap.add_argument("--max-attempts", type=int, default=10)
    ap.add_argument("--json", action="store_true")
    a = ap.parse_args()

    ssh = shlex.split(os.path.expanduser(a.ssh)) + ["-o", "BatchMode=yes"]
    folder = os.path.abspath(os.path.expanduser(a.folder))
    home = os.path.expanduser("~")
    remote = a.remote_folder or ("~/" + os.path.relpath(folder, home) if folder.startswith(home) else folder)

    try:
        here, there = manifest(None, folder), manifest(ssh, remote)
    except Exception as e:
        print(f"ERROR: {e}", file=sys.stderr); sys.exit(2)

    keep = lambda k: not IGNORE.search(k)
    only_here = sorted(k for k in set(here) - set(there) if keep(k))
    only_there = sorted(k for k in set(there) - set(here) if keep(k))
    differ = sorted(k for k in set(here) & set(there) if keep(k) and here[k][0] != there[k][0])
    dataless = sorted(k for d in (here, there) for k, v in d.items() if v[0] == "DATALESS")
    q_here, q_there = queue(None, a.container, a.stale_hours, a.max_attempts), queue(ssh, a.container, a.stale_hours, a.max_attempts)

    def newer(k):
        return "here" if here[k][2] > there[k][2] else "there"

    res = {"folder": folder, "remote_folder": remote, "files_here": len(here), "files_there": len(there),
           "only_here": only_here, "only_there": only_there,
           "differ": [{"path": k, "newer": newer(k)} for k in differ],
           "dataless": dataless, "queue_here": q_here, "queue_there": q_there}
    bad = bool(only_here or only_there or differ or dataless
               or any(q.get("stuck_apply") or q.get("pending_upload") for q in (q_here, q_there)))

    if a.json:
        print(json.dumps(res, ensure_ascii=False, indent=2))
    else:
        print(f"here : {folder} ({len(here)} files)\nthere: {remote} ({len(there)} files)")
        for title, items in (("ONLY HERE", only_here), ("ONLY THERE", only_there)):
            for k in items:
                print(f"{title:<11} {k}")
        for d in res["differ"]:
            print(f"DIFFER      {d['path']}  (newer: {d['newer']})")
        for k in dataless:
            print(f"DATALESS    {k}  (listed, but no content; cannot download)")
        for name, q in (("here", q_here), ("there", q_there)):
            if q.get("error"):
                print(f"QUEUE {name}: could not read brctl: {q['error']}"); continue
            for s in q["stuck_apply"]:
                print(f"STUCK {name}: {s['state']} attempts={s['attempts']} last={s['last_h']}h ago  under {s['where']}")
            if q["pending_upload"]:
                print(f"UPLOAD {name}: {q['pending_upload']} item(s) waiting to upload")
        print("\nRESULT:", "DRIFT/STUCK, see SKILL.md 'Two Macs drifted'" if bad else "in sync")
    sys.exit(1 if bad else 0)


if __name__ == "__main__":
    main()
