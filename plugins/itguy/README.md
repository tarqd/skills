# itguy

Skills for looking after your computer.

```
/plugin marketplace add tarqd/skills
/plugin install itguy@tarq
```

## disk-cleanup

Finds what is using disk space and removes what you choose. Ask Claude something like "what's
taking up space on my Mac?" or "free up some space in ~/Development".

1. **Scan**: a read-only report of the biggest folders and files, build output, caches and installers.
2. **Suggest**: build output in projects you have not touched lately, apps with no sign of recent use, data
   left by deleted apps, duplicate files and old installers.
3. **List**: the items you agree to remove go into a plain text file, one path per line.
4. **Confirm**: Claude shows the items and the volume before and after, then asks whether to move
   them to the Trash, delete them permanently, or cancel.
5. **Apply**: the script removes exactly the items in the confirmed plan.

System folders, your home folder and its standard subfolders, SSH keys, keychains, Mail, Messages
and the Photos library are always refused.

The scripts also work on their own, with Python 3.9 or later:

```bash
cd skills/disk-cleanup/scripts
./scan.py ~/Development
./suggest.py builds ~/Development
./suggest.py apps
./suggest.py uninstall "Some App"
./suggest.py leftovers
./suggest.py duplicates
./cleanup.py run list.txt    # previews, asks, then removes
```

Built for macOS. On Linux, moving to the Trash needs `gio` or `trash-cli`.

## startup-items

Shows what starts by itself on your Mac, explains it, and switches off what you choose. Ask Claude
something like "what starts when I log in?" or "what is this background item?".

1. **Scan**: a read-only list of launch agents, daemons, login items and app background items, with
   who made each one, when it runs, and whether its program is missing.
2. **Explain**: what each item does in plain words, or that Claude can't identify it.
3. **List**: the items you pick go into a plain text file, one per line.
4. **Confirm**: Claude shows the items, warnings and exact commands, then asks whether to disable
   them from the next login, disable and stop them now, or cancel.
5. **Apply**: the script disables exactly the items in the confirmed plan and records the change, so
   it can be undone.

The scripts never edit or delete the items' files, and always refuse macOS's own items. Commands that
need administrator rights are printed for you to run. Login items that belong to an app are changed in
System Settings. Anything the scan could not read is listed in the report.

The scripts also work on their own, with Python 3.9 or later:

```bash
cd skills/startup-items/scripts
./scan.py
./scan.py zoom               # only matching items
./disable.py run list.txt    # previews, asks, then disables
./disable.py history         # past changes, for ./disable.py restore
```

macOS only. Reading login items needs macOS 13 or later.

## Tests

```bash
python3 -m unittest discover -s tests
```
