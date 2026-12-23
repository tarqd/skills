---
name: disk-cleanup
description: >-
  This skill should be used when the user asks to "free up disk space", "clean up my disk",
  "what's taking up space", "find large files", "find the biggest folders", "my disk is full",
  "startup disk is almost full", "clear caches", "what apps don't I use",
  "remove unused apps", "uninstall this app completely",
  "find leftovers from deleted apps", "find duplicate files", "clean up my Downloads", "clean up old node_modules", or gets a
  "no space left on device" error. Scans volumes or folders for what uses the most space, suggests idle
  build output, unused apps, app leftovers, duplicates and old installers, then
  removes an explicit list of items, to the Trash or permanently, only after the user confirms.
version: 0.1.0
---

# Disk Cleanup

Find what is using space, agree with the user on what can go, then remove exactly that.

Three scripts do the work, using only the Python 3.9+ standard library:

- `scan.py` is read-only. It shows where space went, like GrandPerspective or DaisyDisk in text.
- `suggest.py` is read-only. It finds build output in idle projects, unused apps and what they leave
  behind, and duplicate files.
- `cleanup.py` removes what a list file names, and nothing else.

```bash
S="${CLAUDE_PLUGIN_ROOT}/skills/disk-cleanup/scripts"
```

## 1. Scan

Start with the scope the user named. If they named none, check the volumes, then scan the whole
startup disk. Scan `~` instead for a quicker look, but say that it leaves out the rest of the disk.

```bash
python3 "$S/scan.py" --volumes
python3 "$S/scan.py" / --save "$TMP/scan.json"
python3 "$S/scan.py" /Volumes/Backup              # other volumes are scanned separately
```

`$TMP` stands for the session's scratch directory. A disk can hold millions of files and
take several minutes, so run large scans in the background. Drill down from the saved scan instead
of scanning again:

```bash
python3 "$S/scan.py" ~/Library --load "$TMP/scan.json" --depth 4 --top 25
```

The report has a size tree, the biggest folders at any depth, the biggest files, folders that look
regenerable (`node_modules`, `target`, caches) and installers. Sizes are space occupied on disk. Data shared by
several files (APFS clones, hard links) is counted once, in whichever folder was scanned first.
Quote what an item would free from the preview, not from the scan: for package caches such as uv or
pnpm the two can differ several times over.
On macOS, `/` leaves out the read-only system itself. If the volume uses much more than the scan
found, see "When the numbers do not add up" in `references/what-is-safe.md`.
If the scan lists folders it could not read, tell the user that the picture is incomplete.

## 2. Look for things not in use

Run the ones that fit the request, or all but `uninstall` when the user just wants ideas:

```bash
python3 "$S/suggest.py" builds --load "$TMP/scan.json"            # idle 60+ days
python3 "$S/suggest.py" apps --load "$TMP/scan.json" --idle 365   # default is 180
python3 "$S/suggest.py" uninstall "Some App"                      # one installed app and its data
python3 "$S/suggest.py" leftovers                                 # data of apps already deleted
python3 "$S/suggest.py" duplicates                                # Downloads and Desktop, or name folders
```

`builds` groups build output by project and lists only projects with no commits, checkouts, file
edits or builds in that time. Prefer these over the scan's full "Likely regenerable" list, which
includes projects in daily use. If a line says it has files tracked in git, leave it alone.

`apps` takes the latest of several signs: Spotlight's last-opened date, when the program file was
last read, and when its settings or data changed. This is evidence, not proof, and an update can
make an unused app look used, so the list is incomplete. Present apps as questions ("no sign of use
since March, still need it?") and never add one to the list unless the user picks it by name. For each app:

- Follow the "remove with" hint. Homebrew casks go through `brew uninstall --cask`.
- Mention licences or sign-ins that may need setting up again, and security or work-managed apps
  that an employer may require.
- Run `uninstall` for the data it keeps elsewhere, and ask about that separately from the app.
  Removing it loses settings, sign-ins and possibly documents that exist nowhere else. Check lines
  marked `!` before offering them: they matched by name, or are shared with other apps.
- Have the user quit the app, remove the app first, then its data. Report startup items it lists,
  but leave them in place.

`leftovers` matches Library folders by bundle ID against every app macOS knows about. A match is
evidence, not proof: the app may be on an unplugged disk, or be a command-line tool. Name the app
if known, ask whether the user still uses it, and look inside anything sizeable for documents.

`duplicates` compares full contents, so the matches are certain, but which copy to keep is the
user's choice. The `keep?` line is only a guess from names and dates. Put just the `extra` copies
on the list, and never every copy in a group. A copy in a project or shared folder may be there on
purpose. Installers whose app is already installed are good candidates, unless the user needs that
exact version again.

## 3. Decide what to propose

Size alone is not a reason to remove something. Establish what each item is before proposing it.
Read `references/what-is-safe.md` for common locations, what losing them costs, and the tools
(Docker, Homebrew, Xcode simulators, pnpm) whose data should be cleaned with their own command.

Sort candidates into:

- **Regenerable**: caches and build output. Say what it costs to get back, such as a rebuild.
- **Needs the user's judgment**: downloads, installers, old projects, videos, backups, app data.
  Ask; never assume that old means unwanted.
- **Leave alone**: anything unidentified. Say so rather than guess.

For a project folder or git repository, check for uncommitted, unpushed and stashed work first.
"Regenerable" is matched by name, so check that a `target` or cache folder is not tracked in git
and that no running program is using it.

Show the candidates with sizes and let the user choose which to include.

## 4. Write the list

Write the chosen items to a file in the scratch directory: one absolute path per line, `#` for
comments. Globs are not expanded, so list every item in full.

```
# Rust build output, rebuilds with cargo build
~/Development/old-project/target
~/Downloads/Installer.dmg
```

## 5. Preview

```bash
python3 "$S/cleanup.py" preview "$TMP/cleanup.txt"
```

This removes nothing. It prints every item, warnings, refused items, and the volume before and
after for both modes, then freezes a plan with an ID.

## 6. Confirm, every time

Show the user the items, warnings and before/after figures in a message, because they may not see
command output. Then ask with AskUserQuestion, stating the item count and total size in the
question, with these options:

- **Move to Trash**: recoverable, but frees no space until the Trash is emptied
- **Delete permanently**: frees the space now, cannot be undone
- **Cancel**

Ask even when the user already said "just clean it up": they have not seen this list. An earlier
answer covers only the plan it was given for. If the user changes the selection, edit the list,
preview again and ask again. If no answer is available, stop after the preview.

## 7. Apply

Pass the mode the user picked and the ID of the plan they saw:

```bash
python3 "$S/cleanup.py" apply "$TMP/cleanup.txt.plan.json" --mode trash --confirm <ID>
```

Only the plan is used, so later edits to the list have no effect. Each item is checked again, and
skipped if it was replaced or grew noticeably since the preview.

Report the measured before and after, plus anything skipped or failed. If a move to the Trash
fails, do not switch to permanent deletion; ask. Emptying the Trash is a separate permanent
deletion that needs its own confirmation.

## Rules

- Remove files only through `cleanup.py`, never with `rm`, `find -delete` or `trash`.
- Tool-specific cleanup commands (`docker system prune`, `brew cleanup`) bypass the plan. Show what
  the command will remove, using its dry run if it has one, and get confirmation before running it.
- When `cleanup.py` refuses a path, tell the user why. Do not work around it.
- Items a running program has open are refused, naming the program. Moving them would leave the
  Trash unable to empty ("the item is in use"). Ask the user to quit the program, then preview
  again. Do not stop programs without asking.
- Do not use `sudo`. Outside the home folder many items belong to root, and the preview refuses them
  with "needs administrator rights". Offer the proper route first: an app's uninstaller, Finder
  (which asks for a password), or the tool's own command.

To do it without Claude, the user can run `cleanup.py run LIST` in a terminal, which previews and
asks the same question itself.
