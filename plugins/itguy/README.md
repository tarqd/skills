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

## Tests

```bash
python3 -m unittest discover -s tests
```
