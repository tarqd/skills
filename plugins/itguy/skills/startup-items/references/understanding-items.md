# Understanding startup items

Establish what an item is on this machine before describing it. Names below are starting points.

## Kinds

- **Launch agent**: runs as the user, from login. Can show windows and menu bar icons.
- **Launch daemon**: runs from startup, usually as root, for all users. Often a helper that an app
  installed after asking for a password.
- **App that opens at login**: a normal app, opened as if the user had clicked it.
- **Login helper, or agent inside an app**: a small program that belongs to the app and goes away
  with it. Often its only job is to open the main app.

## States

| Report says | Meaning |
|---|---|
| enabled / on | Allowed to start |
| disabled | launchd will not load it. If still loaded, it goes at the next login or restart |
| switched off in System Settings | The user turned it off there |
| off | The app has not switched its helper on |
| running | Has a process now |
| loaded, not running | Waiting for its trigger; uses next to nothing |
| not loaded | launchd does not have it, even if it is enabled |

"When another program asks for it" means it starts on demand. These are cheap to keep, and turning
one off tends to break the app that asks.

## Flags

| Flag | Possible innocent reasons | What to check |
|---|---|---|
| Program is missing | App removed without its uninstaller; app moved or renamed | Is the app still installed or wanted? |
| Program is in the Trash | App thrown away but the Trash not emptied | Did the user mean to remove it? |
| A script | Admin tools and developer tools are often scripts | Read the script |
| No signature | Old or home-built software | Where did it come from? File dates, folder |
| Signed only locally | Homebrew and self-built programs | Is it under `/opt/homebrew`? |
| Apple name without Apple's signature | Rare. Real Apple jobs live in `/System/Library` | Take seriously. The script refuses it, because launchd goes by name and could switch off Apple's job instead |
| Wrong owner, or others can change its file | Sloppy installer | launchd's manual says such files must not load, so it is probably inactive |
| Names no job | Emptied by an updater to retire it (Google does this) | Nothing to disable |

A signature shows who made a program, not that it is wanted. For a program run through `sh`,
`python` or similar, the script is what counts, and the scan checks that.

## Common items

| Looks like | Usually | Without it |
|---|---|---|
| `*update*`, `*updater*`, `com.google.keystone*`, `GoogleUpdater`, `com.microsoft.update.agent` | Update checkers | The app may stop updating, security fixes included. Suggest manual updates, or keep it |
| `*.helper`, `*Helper` in `/Library/PrivilegedHelperTools` | Runs admin tasks for its app | The app asks for a password again, or a feature fails |
| `*Launcher`, `*LaunchAtLogin*` | Opens the main app at login | The app has to be opened by hand |
| `com.docker.*`, `podman`, `homebrew.mxcl.*` | Developer services | Containers or databases do not start by themselves. For Homebrew use `brew services` |
| Logitech, Elgato, Focusrite, Wacom | Device drivers and settings | Buttons, profiles or the device itself may stop working |
| `com.adobe.*`, Creative Cloud | Updates, licence checks, sync | Usually fine; apps may complain about the licence |
| Zoom, Teams, Slack, Spotify | Updates, or opening at login | Usually fine. Use the app's own setting |
| 1Password, GPG tools, YubiKey | Password and key access | Browser filling or signing may stop |

## Work Macs

Mosyle, Jamf, Kandji, Munki, Intune and Kolide manage the Mac. SentinelOne, CrowdStrike and
Defender protect it. GlobalProtect, Zscaler and Cisco connect it. The user may not be allowed to
disable them, several come back by themselves, and doing it can block access to work systems.
Suggest asking IT, even for an item that looks like an orphan.
