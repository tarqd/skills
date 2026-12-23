# Where startup items come from, and what can be read

Checked on macOS 26.7. Other versions may differ; the scan reports what it could not read.

| Source | What it holds | Access | Used |
|---|---|---|---|
| `~/Library/LaunchAgents` | Agents for this user | Open | Always |
| `/Library/LaunchAgents` | Agents for every user | Open | Always |
| `/Library/LaunchDaemons` | Daemons, usually run as root | Open to read, root to change | Always |
| `launchctl print`, `print-disabled` | Loaded, running, disabled | Anyone may read, including the system domain | Always |
| `/private/var/db/com.apple.backgroundtaskmanagement/BackgroundItems-v*.btm` | Login items, and items apps register through SMAppService | No prompt. Its permissions let anyone read it, but macOS may still refuse without Full Disk Access | Always tried |
| `sfltool dumpbtm` | The same database | Administrator password dialog | `--sfltool`, only if the file could not be read |
| System Events, through `osascript` | Only the "Open at Login" apps | May show an Automation permission dialog | `--system-events` |

The database read was tested from a terminal that has Full Disk Access, so whether it works without
it is not known. When it fails, choose with the user:

1. Look at System Settings > General > Login Items & Extensions together. Needs no permission.
2. `--system-events`: covers apps that open at login, but not helpers or background items.
3. `--sfltool`: covers everything, needs an administrator password.
4. Give the terminal Full Disk Access. This is a broad, lasting permission, so do not suggest it
   just for this.

The database's format is private to Apple and can change with any update. It can also lag behind
System Settings for a while.

## Not covered

Say so if the user's question depends on one of these:

- macOS's own jobs in `/System/Library`. Most cannot and should not be changed
- Items of other users on this Mac
- `cron` (`crontab -l`), login hooks, and shell startup files such as `~/.zprofile`
- System extensions (network filters, endpoint security), in the same settings pane under Extensions
- Quick Look, Spotlight and Dock tile plug-ins, which that pane also lists
- Browser extensions, and apps reopened because "Reopen windows when logging back in" was ticked

## How disabling works

From `man launchctl`:

- `disable` stops launchd from loading the service "until it is once again enabled. This state
  persists across boots". It is kept by launchd, not in the `.plist`, so the file stays as it was.
- `bootout` removes the service from its domain now, which quits it. By itself it does not last: the
  item loads again at the next login. Mode `now` uses both, `disable` first.
- `enable` reverses `disable`, and `bootstrap` loads the file again. Loading fails while disabled,
  so restoring runs them in that order.
- Agents use the domain `gui/<user id>`, which the user may change. Daemons use `system`, where
  "root privileges are required to make modifications".

Consequences:

- Disabling an agent from `/Library/LaunchAgents` affects this account only.
- System Settings keeps its own switch for the same item, and may still show it as on.
- An app can enable its item again, or install it under another label, when it is opened or updated.
  If an item keeps coming back, use the app's own setting.
- The output of `launchctl print` is, by its manual, "NOT API". The scripts take only loaded (from
  the exit code), state, pid and path from it, and report "unknown" for anything they do not find.
