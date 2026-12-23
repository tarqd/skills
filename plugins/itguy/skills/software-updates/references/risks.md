# Judging updates

What to tell the user before they choose, and why the report says what it says.

## Databases

| Package | What to know |
|---|---|
| `postgresql@N` | A new N is a separate formula and a data migration (`pg_upgrade` or dump and restore). Updates within one N are safe for the data; restart the server |
| `mysql`, `mariadb` | The first start of a new version may upgrade the data files. Going back usually needs a dump taken before |
| `mongodb-community` | Go up one major version at a time |
| `redis`, `valkey` | Usually reads old data; older versions may not read new files |
| `elasticsearch`, `opensearch` | Major versions need compatible indexes |
| `meilisearch` | Check its notes even for minor versions: the database may have to be exported and imported |
| `duckdb` | Older versions may not open files written by a newer one |

Recommend a dump or copy of the data before any of these. Check the project's upgrade notes for the exact
versions instead of relying on this table.

## Languages, runtimes and compilers

- `python@3.x`: a new 3.x is a separate formula. Virtual environments and `pipx` tools tied to an old one
  can break once that is removed or changed.
- `node`: a new major version can break global npm packages and native modules. `node@22` stays on 22.
- `ruby`, `php`, `perl`: installed gems and extensions may need reinstalling.
- `openjdk`, `temurin`, `dotnet-sdk`: projects may ask for a specific version. Check before replacing the
  only one installed.
- `go`, `rust`, `llvm`, `gcc`: usually fine, but builds that depend on an exact version can fail.

If the user relies on one version, suggest the versioned formula (`node@22`) or a version manager.

## Homebrew behaviour

- **Dependencies and dependents.** `brew upgrade NAME` also upgrades what NAME needs, and installed
  packages that use what changed. The preview gets both from `brew upgrade --dry-run`. Homebrew may also
  reinstall packages whose links broke, which it only finds out afterwards.
- **Settings.** The scripts always set `HOMEBREW_NO_AUTO_UPDATE` (versions stay as previewed),
  `HOMEBREW_NO_INSTALL_CLEANUP` (nothing is deleted), `HOMEBREW_NO_UPGRADE_QUIT_CASKS` (no apps are quit),
  `HOMEBREW_NO_SUDO` and `HOMEBREW_NO_ASK`. Older versions of Homebrew ignore those they do not know.
- **Casks that update themselves.** `brew outdated` leaves some of these out unless asked, so the check
  uses `--greedy`. "Also updates itself" means that updating inside the app works too. Homebrew's record
  can be behind the real app, so the report shows the app's own version where Homebrew gives it.
- **Casks needing a password.** Installer packages, system services and apps owned by root need
  administrator rights. The script leaves these to the user, who runs the printed command in a terminal.
- **Pins.** `brew pin NAME` holds a package. A pinned dependency can stop other packages from upgrading.
- **Ignored packages.** Homebrew skips packages from taps that the user has not trusted, without
  mentioning them in `brew outdated`. The report lists them as not checked. Whether to trust a tap is the
  user's decision.

## macOS

- An upgrade to a new major version (26 to 27) differs from an update within one (26.7 to 26.8). Before an
  upgrade, check that needed apps, drivers, VPN and security software support it, and that there is a
  recent backup.
- The report may say that a version was offered before but is not listed now. That comes from a file Apple
  does not document, so present it as a hint. Common causes: an organisation delaying updates, or a
  version that was withdrawn.
- Installing needs an administrator's password. On Apple silicon, System Settings is the simplest route
  when a restart is involved.

## Managed Macs

With MDM, updates may be delayed, forced by a deadline, or handled by a tool such as Managed Software
Center or a self-service app. Homebrew and self-updating apps usually still work, but security, VPN and
management software should be left to the organisation.

## App Store

`mas` is optional and is not needed to update: the App Store app lists the same updates. `mas outdated`
finds apps through Spotlight and compares versions with Apple's public catalogue, so it can miss some or
report wrong ones. Updating with `mas` needs a password.

## Version numbers

The groups come from comparing the leading numbers. Known weak spots:

- Projects below 1.0 can break things in any release, yet these are listed as routine.
- Some projects raise the first number at every release (`gcloud-cli`), so a "major jump" means little.
- Versions that look like dates (2026.12.14) never count as a major jump.
- A lower number on offer usually means that a formula went back to a supported branch.
- Anything without leading numbers, such as `latest` or `HEAD`, is unclear.
