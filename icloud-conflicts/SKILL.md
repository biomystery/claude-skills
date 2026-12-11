---
name: icloud-conflicts
description: Finds and resolves iCloud Drive conflict copies ("Note 2.md" next to "Note.md") in an Obsidian vault or any iCloud folder — classifies each pair (identical / copy older / copy newer / app state / diverged / binary), moves the safe ones to a dated trash folder with a manifest, and merges diverged notes line-by-line so nothing is lost. Use when the user says "icloud sync issue", "conflict copies", "冲突副本", "duplicate ' 2' files", or after editing the same vault from two Macs.
user-invocable: true
---

# iCloud Conflicts

When two machines write the same file before iCloud syncs, iCloud keeps both: `Note.md` plus `Note 2.md` (sometimes ` 3`, ` 4`). Obsidian shows both, links keep pointing at the original, and edits made in the copy look lost. This skill finds every copy, decides which ones are safe to clear, and merges the rest.

Scripts (Python 3 stdlib only):
- `$SKILL_DIR/scripts/icloud_conflicts.py`: conflict copies on **this** machine.
- `$SKILL_DIR/scripts/compare_machines.py`: **silent drift between two Macs** (read-only).

Run both. A one-machine scan cannot see the worst failure, where one Mac stops syncing, still reports "caught-up", and nothing named `2.md` ever appears.

## Workflow

1. **Check sync is settled.** Run the script dry. Its header line prints `icloud: caught-up` (from `brctl status` on macOS) and the number of undownloaded `.icloud` placeholders. If it is not caught up, wait: resolving mid-sync breeds new copies.

   ```bash
   python3 "$SKILL_DIR/scripts/icloud_conflicts.py" "<vault>" --diff
   ```

2. **Read the report.** Each pair is one of:

   | Kind | Meaning | Action |
   |---|---|---|
   | `IDENTICAL` | byte-identical | trash copy (auto) |
   | `COPY_OLDER` | every meaningful line of the copy is already in the original | trash copy (auto) |
   | `COPY_NEWER` | the copy holds everything the original has, and more | copy replaces original; old original trashed (auto) |
   | `APP_STATE` | under `.obsidian/` (workspace, plugin data/state) | trash copy, live file stays (auto) |
   | `DIVERGED` | both sides have unique lines | **merge by hand** (step 4) |
   | `BINARY` | PDF/image/etc. that differ | ask the user which to keep |
   | `LINKED` | a note links to `[[Name 2]]`: probably a real title like "Level 2" | skipped, leave alone |

   "Meaningful" ignores blank lines, empty bullets, frontmatter `updated:`/`modified:`, daily-note nav/weather lines, and a template field filled in on one side only (`MITs:` vs `MITs: 1) ...`). Add more with `--ignore REGEX`.

3. **Clear the safe ones.**

   ```bash
   python3 "$SKILL_DIR/scripts/icloud_conflicts.py" "<vault>" --apply
   ```

   Nothing is deleted: files move to `~/.Trash/icloud-conflicts-<vault>-<stamp>/` in their vault layout, with `manifest.tsv` recording every move. Undo = move back.

4. **Merge each `DIVERGED` pair** (the `--diff` output lists `copy only` / `orig only` lines):
   - Read both files fully. Keep the **original's** path (links point there).
   - Insert each `copy only` line into the original under the same heading/parent bullet it sat under in the copy. Keep the note's ordering convention (e.g. reverse-chronological timestamps in a journal).
   - When the two sides hold different versions of the same line, keep the longer/more complete one and mention the other in the report.
   - Set frontmatter `updated:` to the later of the two.
   - Re-run the dry run: the pair should now be `COPY_OLDER`. Then `--apply`.
   - For daily journals, after merging run the format check from the log-to-journal skill: `python3 <log-to-journal>/scripts/journal_lint.py FILE --fix --sort` (repairs bullets, time-first, tab indents, newest-first order; never changes wording).
   - If the two files are clearly different notes (same auto-generated name like `Untitled 1`), don't merge — ask the user to rename one.

5. **Report**: counts per kind, what was merged (one line per file), trash folder path. Don't open with the totals alone: say whether any content needed merging.

## Two Macs drifted (silent stall)

```bash
python3 "$SKILL_DIR/scripts/compare_machines.py" --ssh "ssh -i ~/.ssh/<key> <user>@<other-mac>" --folder "<vault>"
```

Prints files only here / only there / different (with which side is newer), dataless stubs (listed but no content), and each Mac's stuck iCloud work from `brctl status`: apply jobs retried many times, `pending-scan` items older than `--stale-hours`, and uploads still waiting. Exit 1 = drift or stuck, 0 = in sync.

If it reports drift:
1. **Back up every differing or one-sided file from both Macs** (tar over ssh into a dated folder on each machine) before changing anything.
2. **Restart iCloud on the stuck Mac**: `killall bird cloudd` (they relaunch on their own). Within a minute or two, waiting uploads go out, and iCloud resolves each clash by keeping one version and saving the other as `Name 2.md`.
3. Re-run both scripts. Merge each `DIVERGED` pair (step 4 above) **on one machine only**, trash the copies, and re-run `compare_machines.py` until it reports only the stuck-job leftovers or nothing.
4. **Dataless stubs** whose file is gone from iCloud can't be downloaded. Restore them from version control or backups if possible, and say when the restored copy may be older.
5. Leftover stuck jobs that point at items already identical on both Macs are harmless bookkeeping; a restart of that Mac clears them.

Schedule `compare_machines.py` (report-only) on one Mac to catch a stall within hours instead of days.

## Multiple machines

- iCloud propagates moves and deletes, so **run on one machine only**, the one where sync shows `caught-up`. Running on both at once can re-create copies.
- A machine that was asleep or offline may still upload its stale copies afterwards, and they can come back. Re-run the dry run on the other machine the next time it's online. Copies that come back are almost always `COPY_OLDER` and clear automatically.
- Install on each machine by linking the skill (`scripts/link-skills.sh` in this repo). The vault path is the same on every Mac (`~/Library/Mobile Documents/iCloud~md~obsidian/Documents/<Vault>`).

## Why copies keep happening (tell the user when relevant)

Conflicts come from **two writers touching the same file within the sync window**. Common sources:
- The same daily note open in Obsidian on two Macs, especially with plugins that rewrite the file on open or edit (auto `updated:` timestamps, linters, templates that fetch weather).
- Agents or scripts editing the vault on one machine (e.g. over SSH) while Obsidian on another machine has the same note open.
- A Mac waking from sleep with offline edits.

To reduce them: one writer per file at a time; close today's note on the idle machine; avoid plugins that write on open.

## Optional: scheduled checks

A daily report-only run (no `--apply`) on an always-on machine surfaces new copies early. For example, with launchd or cron: `python3 .../icloud_conflicts.py "<vault>" --json > ~/Library/Logs/icloud-conflicts.json`. Leave `--apply` to an interactive session so diverged merges get reviewed.
