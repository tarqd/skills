---
name: software-updates
description: >-
  This skill should be used when the user asks "what needs updating", "what's out of date on my Mac",
  "update my apps", "are there any macOS updates", "check for software updates", "is my Mac up to date",
  "brew outdated", "upgrade my Homebrew packages", "update Homebrew casks", or "any App Store updates".
  Checks macOS, Homebrew, the App Store and apps that update themselves, then applies only the updates
  the user picks and confirms. Not for a project's own dependencies, such as npm, pip or cargo packages.
version: 0.1.0
---

# Software Updates

Show what is out of date on this Mac, agree with the user on what to update, then update exactly that.

Two scripts do the work, using only the Python 3.9+ standard library:

- `check.py` is read-only. It lists what is out of date, and what could not be checked.
- `update.py` updates the Homebrew items a list file names, and nothing else. For everything else it
  prints what the user has to do.

```bash
S="${CLAUDE_PLUGIN_ROOT}/skills/software-updates/scripts"
```

`$TMP` below stands for the session's scratch directory.

## 1. Check

```bash
python3 "$S/check.py"
```

It takes up to a minute, mostly waiting for Apple. Options:

- `--refresh` runs `brew update` first. Without it, Homebrew answers from the list it last fetched, and
  the report gives that list's age. Refreshing installs no packages, but does update Homebrew itself.
  When the list is over a day old, offer this rather than call the results current.
- `--vulnerabilities` asks OSV.dev which outdated formulae have known vulnerabilities. It sends package
  names and versions to that service, so ask the user first.
- `--all` lists every dependency with its versions. `--json` gives everything in full.

## 2. Summarise

Lead with what matters, not with the full list. A Mac with Homebrew often has over a hundred routine
updates; give the count and a few the user is likely to recognise.

- **Not checked is not up to date.** Name every source marked NOT CHECKED and every "Not checked" note,
  with where to look instead. Never say "everything is up to date" while there are any.
- **Security**: use the word only for items in the "Security fixes" group. Other updates, Safari
  included, may contain fixes that the source does not mention. Apple describes its own at
  https://support.apple.com/100100.
- **Major version jumps** are judged from the numbers alone. Databases and language runtimes deserve a
  warning each: see `references/risks.md` before recommending any.
- **Unclear version change**: say that it is unclear. Do not guess which version is newer.
- **Pinned**: someone held it back on purpose. Mention it, and do not suggest unpinning without a reason.
- **Managed Mac**: the employer may delay or enforce updates. Do not suggest ways around that; point to
  the organisation's own tool or IT team.
- **Apps that update themselves**: list the names once and say to update inside the app. Their versions
  were not compared with anything.

## 3. Let the user choose

Offer sensible sets, such as "the routine ones you use directly", "add these two major ones", or named
items. "Update everything" still needs an explicit list; write it out from the check. Recommend leaving
out major jumps the user has not thought about, and running apps they do not want to quit now.

Before a macOS upgrade, ask whether there is a recent backup. The report shows the latest Time Machine
backup if it can see one; the user may use something else.

## 4. Write the list

One id per line, exactly as the check prints it, in a file in the scratch directory. `#` starts a comment.

```
brew:ripgrep
cask:skim      # quit Skim first
macos:Safari27.3.1TahoeAuto-27.3.1
```

## 5. Preview

```bash
python3 "$S/update.py" preview "$TMP/updates.txt"
```

This updates nothing. It asks Homebrew for a dry run, then prints the items, the other packages that
change with them, the exact commands, what is left for the user, and what is refused. It freezes the
Homebrew part as a plan with an ID.

One formula can pull in many others, both what it needs and what uses it. If that brings in a major jump
or something the user did not expect, say so and suggest a smaller list.

## 6. Confirm, every time

Show the user the items, the other packages affected, the warnings and the commands in a message, because
they may not see command output. Then ask with AskUserQuestion, stating how many items were chosen and
how many packages change in total, with these options:

- **Run these updates**
- **Cancel**

Ask even when the user already said "just update it all": they have not seen this plan. An earlier answer
covers only the plan it was given for. If the selection changes, edit the list, preview and ask again. If
no answer is available, stop after the preview.

## 7. Apply

```bash
python3 "$S/update.py" apply "$TMP/updates.txt.plan.json" --confirm <ID>
```

Large updates can take many minutes, so run them in the background. Only the plan is used. Items are
skipped if they changed, were pinned or were opened since the preview, and all are skipped if Homebrew
would now touch other packages too.

Afterwards the script compares what is installed with what was planned. Report what was updated, skipped
and failed, using those results rather than the exit code. Quote Homebrew's error for failures. Then:

- Repeat the steps left for the user: macOS, App Store, and casks that need a password.
- Say which running tools and services need a restart, and let the user decide when.
- Old versions are kept. Freeing that space is `brew cleanup`, a separate request.

## Rules

- Update only through `update.py`. Never run `brew upgrade` directly, least of all without names.
- Do not run `sudo`, `softwareupdate --install`, `mas upgrade` or anything that restarts the Mac. Give the
  user the command or the place in System Settings.
- When `update.py` refuses an item, tell the user why. Do not work around it, for example by unpinning,
  quitting an app or running `brew trust` without being asked.
- Do not fetch other apps' update feeds.

To do it without Claude, the user can run `update.py run LIST` in a terminal, which previews and asks the
same question itself.
