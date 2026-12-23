# What is usually safe to remove

Guidance for judging scan results. Verify what an item is on this machine before proposing it.

## Regenerable

| Location | What it costs to remove |
|---|---|
| `node_modules` beside a `package.json` | Reinstall. Check for a lockfile and local patches |
| `target` beside `Cargo.toml` or `pom.xml` | Full rebuild. May hold a release binary in use |
| `.build`, `.next`, `.nuxt`, `.turbo`, `.gradle` | Rebuild |
| `.venv`, `venv` | Recreate. Check that dependencies are written down somewhere |
| `.terraform` | `terraform init`. Check for a local `terraform.tfstate` inside: that is not regenerable |
| `~/Library/Developer/Xcode/DerivedData/*` | Rebuild and reindex |
| `~/Library/Developer/Xcode/iOS DeviceSupport/*` | Copied again when a device with that OS connects |
| `~/Library/Caches/*`, `~/.cache/*` | Slower first use, new downloads. Quit the app first |
| `~/.cache/huggingface`, other model caches | Large downloads; some models may no longer be available |
| `~/Library/Logs/*` | Troubleshooting history |

## Use the tool's own command

These keep indexes or shared data that direct deletion can break. Each needs the user's
confirmation, as it does not go through `cleanup.py`.

| Data | See what there is | Clean |
|---|---|---|
| Docker | `docker system df` | `docker system prune` (`--volumes` also deletes data such as databases) |
| Homebrew | `brew cleanup -n` | `brew cleanup` |
| Xcode simulators | `xcrun simctl list devices unavailable` | `xcrun simctl delete unavailable` |
| Simulator runtimes | `xcrun simctl runtime list` | `xcrun simctl runtime delete <id>` |
| pnpm store | `pnpm store path` | `pnpm store prune` |
| npm | `npm config get cache` | `npm cache clean --force` |
| Go modules (read-only files, so deletion fails) | `go env GOMODCACHE` | `go clean -modcache` |
| uv (mostly shared with virtualenvs, so frees less than its size) | `uv cache dir` | `uv cache prune` |
| Git worktrees | `git worktree list` | `git worktree remove <path>` |
| Git history | `git count-objects -vH` | `git gc` |
| Ollama models | `ollama list` | `ollama rm <model>` |
| Time Machine local snapshots | `tmutil listlocalsnapshots /` | macOS removes these itself when space runs low |

Docker Desktop, OrbStack and virtual machines store everything in one disk image. Deleting the
image deletes every container, volume and VM in it.

## Outside the home folder

| Location | What it is and how to reduce it |
|---|---|
| `/Applications` | Apps. Offer unused ones, and use an uninstaller where there is one. Finder can remove root-owned apps |
| `/Library/Developer/CoreSimulator` | Simulator runtimes, often tens of GB. Use `xcrun simctl runtime delete` |
| `/Library/Developer/CommandLineTools` | Compilers and git. Leave alone |
| `/Library/Caches`, `/Library/Logs` | Shared caches and logs, mostly root-owned |
| `/Library/Application Support` | Shared app data: audio libraries, printer drivers, leftovers. Ask |
| `/Library/Updates`, `/macOS Install Data` | Staged macOS updates. Installing the update clears them |
| `/opt/homebrew`, `/usr/local` | Homebrew. `brew cleanup`, `brew autoremove`, `brew uninstall <name>` |
| `/nix` | `nix-collect-garbage` |
| `/private/var/folders` | Per-user temp and caches. Cleared by macOS; restarting helps. Running apps use it |
| `/private/tmp` | Temporary files. Check that nothing running needs them |
| `/Users/<other>`, `/Users/Shared` | Other people's files. Leave alone unless they agree |
| `/private/var/lib/docker`, `/var/log/journal` (Linux) | `docker system prune`, `journalctl --vacuum-size=500M` |

## Needs the user's judgment

- `~/Downloads`, and `.dmg`, `.pkg`, `.iso` files: often leftovers, but some cannot be downloaded again
- `~/Library/Application Support/MobileSync/Backup`: iPhone and iPad backups, possibly the only copy.
  Manage them in Finder
- `~/Library/Developer/Xcode/Archives`: needed to symbolicate crashes from shipped builds
- `~/Library/Application Support/*` and `~/Library/Containers/*`: real app data, not cache. Leftovers
  of an uninstalled app may qualify once the user confirms it is gone
- Old projects: check `git status`, unpushed branches, stashes, and untracked files such as `.env`
- Videos, recordings, photos

## Leave alone

- `/System`, `/private/var/db`, `/private/var/vm` (swap and sleep image)
- `.git` internals; use `git gc`
- Password stores, keys, Mail and Messages data, photo libraries
- Files inside iCloud Drive, Dropbox or Google Drive folders: deleting them also deletes them
  from the cloud and other devices. To save local space, use Finder's "Remove Download"

## What apps keep in `~/Library`

| Folder | Contents | If removed |
|---|---|---|
| `Containers`, `Group Containers` | Everything a sandboxed app stores, documents included | Data loss |
| `Application Support` | Databases, projects, plug-ins, profiles | Data loss |
| `Preferences` | Settings, sometimes licence keys | Settings reset |
| `Saved Application State`, `HTTPStorages`, `WebKit` | Open windows, cookies, web data | Signed out |
| `Caches`, `Logs` | Regenerable | Nothing lasting |
| `Application Scripts` | Usually empty | Nothing |

macOS protects some of `Containers`. If removal fails with "Operation not permitted", the terminal
needs Full Disk Access, or the user can move the folder to the Trash in Finder.

## When the numbers do not add up

- **Trash**: moved items use the same space until it is emptied.
- **Snapshots**: a local Time Machine snapshot can keep deleted data until it expires, usually
  within a day.
- **Shared data**: APFS clones (uv, pnpm, Finder's Duplicate) and hard links use the same blocks
  under several names. `du` and Finder can count each clone in full. The space returns only when the
  last one goes, so the preview leaves shared data out and reports how much stays in use.
- **Swap and sleep image**: held in `/private/var/vm`; restarting shrinks swap.
- **Purgeable space**: Finder counts it as available; `df` and these scripts do not.
- **"The item is in use" when emptying the Trash**: a program still has it open. Find it with
  `lsof -w -n -P | grep "/.Trash/"`, have the user quit it, and empty again.
- **Open files**: space returns when the program that holds a deleted file quits.
