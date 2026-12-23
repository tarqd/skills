---
name: startup-items
description: >-
  This skill should be used when the user asks "what starts when I log in", "what runs at startup on
  my Mac", "show my login items", "disable login items", "stop this app opening at login",
  "what is this background item", "what is this launch agent", "a background item was added",
  "clean up LaunchAgents", or wants to undo such a change. Lists launch agents, daemons, login items
  and app background items on macOS, explains them, and reversibly disables the ones the user picks.
  Not for general slow-Mac or disk-space requests.
version: 0.1.0
---

# Startup Items

Show what starts by itself on this Mac, explain it, and switch off only what the user picks, in a
way that can be undone.

Two scripts do the work, using only the Python 3.9+ standard library:

- `scan.py` is read-only. It lists startup items with evidence about each.
- `disable.py` disables what a list file names, and nothing else. It also undoes that.

```bash
S="${CLAUDE_PLUGIN_ROOT}/skills/startup-items/scripts"
```

## 1. Scan

```bash
python3 "$S/scan.py"                  # everything readable without a permission dialog
python3 "$S/scan.py" zoom logi        # only matching items: name, label, vendor or program
python3 "$S/scan.py" --flagged        # only items with something worth asking about
```

For "what is this background item", scan for its name. macOS often shows the developer's name
rather than the app's, so search for that too.

If the report has a "NOT READ" section, tell the user what is missing. Never present the list as
complete then. Two opt-in flags may fill the gap, but both can show a macOS dialog. Say which one
and why, and run it only after the user agrees:

- `--sfltool` asks for an administrator password
- `--system-events` may ask to let the terminal control System Events

See `references/sources.md` for what each source covers and the quieter alternatives.

## 2. Explain

Lead with a short summary: how many items, how many are running, and the few that matter. Group the
rest by app or vendor instead of repeating the report. For each item the user cares about, say in
plain words what it does, whose it is, when it runs, and what stops working without it.

Read `references/understanding-items.md` for what the states and flags mean and for common items.
Keep evidence and conclusions apart:

- Say what is known from the scan (vendor, app, program) and what is a guess from the name.
- When an item cannot be identified, say so. Offer to look at its file, or the script it runs.
- **Missing program**: often left behind by a removed app. Ask whether the app was removed; it may
  also have moved, or be reinstalled later.
- **Unsigned or locally signed**: normal for scripts, Homebrew and home-built tools. It is a reason
  to ask, not a sign of malware.
- "Loaded, not running" uses next to nothing. Do not oversell what disabling it gains.

## 3. Let the user choose

Never pick for the user. Present candidates as questions ("Loom opens at every login, do you want
that?"). Lines marked `!` need more care:

- **Managed by your organization**, or device management: recommend asking IT first. It may be
  required, and may come back by itself.
- **Security, VPN, backup or sync**: say what protection or access would stop.

These marks match on names, so they can miss items or be wrong. Apply the same care to anything
that looks like one of these without a mark.

Then sort by how each can be switched off:

| Item | How |
|---|---|
| Launch agents, in your home folder or for all users | `disable.py`, for this account only |
| Launch daemons | `disable.py` prints `sudo` commands for the user to run |
| Apps that open at login, helpers and agents inside apps | The app's own setting, or System Settings > General > Login Items & Extensions |
| macOS's own items | Leave alone |

For the third row, name the exact entry to look for in System Settings. Do not try to change it with
other commands.

## 4. Write the list

Write the chosen items to a file in the session's scratch directory (`$TMP` below): one per line,
the path of the `.plist` file or the label, `#` for comments. Wildcards are not expanded.

```
# Left over from OneDrive, which was removed
/Library/LaunchAgents/com.microsoft.SyncReporter.plist
```

## 5. Preview

```bash
python3 "$S/disable.py" preview "$TMP/startup.txt"
```

This changes nothing. It prints each item, its warnings, the exact commands and refused items, then
freezes a plan with an ID.

## 6. Confirm, every time

Show the user the items, warnings and refusals in a message, because they may not see command
output. Then ask with AskUserQuestion, stating the number of items, with these options:

- **Disable from next login**: what is running now keeps running until then
- **Disable and stop now**: also quits it, which can interrupt what it is doing
- **Cancel**

Ask even when the user already said "just turn it off": they have not seen this list. An earlier
answer covers only the plan it was given for. If the selection changes, edit the list, preview again
and ask again. If no answer is available, stop after the preview.

## 7. Apply

Pass the mode the user picked (`next-login` or `now`) and the ID of the plan they saw:

```bash
python3 "$S/disable.py" apply "$TMP/startup.txt.plan.json" --mode next-login --confirm <ID>
```

Report what was disabled, skipped or failed. Give the user any printed `sudo` commands to run in
their own terminal, and say those items are unchanged until they do. Always pass on the undo command.

## 8. Undo

Each change is recorded in `~/Library/Application Support/itguy/startup-items/`.

```bash
python3 "$S/disable.py" history                        # past changes and how each item stands today
python3 "$S/disable.py" restore <record>               # shows what it would do, and an ID
python3 "$S/disable.py" restore <record> --confirm <ID>
```

Restoring can start programs again, so show the first output and get a yes before confirming.
If something breaks after a change, offer this first.

## Rules

- Disable items only through `disable.py`, never by calling `launchctl` directly.
- Never delete, move or edit `.plist` files. To remove leftovers for good, point to the app's
  uninstaller; anything else is a separate request with its own confirmation.
- Do not use `sudo`, and do not run the printed `sudo` commands. They are for the user.
- When `disable.py` refuses an item, say why. Do not work around it.
- Do not call an item malicious. If one looks suspicious, give the evidence and suggest a check with
  security software, or with IT on a work Mac. Disabling it is not a clean-up.

To do it without Claude, the user can run `disable.py run LIST` in a terminal, which previews and
asks the same question itself.
