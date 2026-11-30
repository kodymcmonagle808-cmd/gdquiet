# Code signing policy

**GD Quiet releases are not code-signed yet.** Windows may show a SmartScreen
warning ("Windows protected your PC") the first time you run the installer;
click **More info**, then **Run anyway**. We plan to reapply to the
[SignPath Foundation](https://signpath.org/) open-source program once the
project is more widely used.

## What will be signed

Once signing is set up, the installer, `GDQuiet-Setup.exe`, will be signed.
Since 6.0.0 it is a permanent installer that only changes when the launcher
does; app updates are downloaded by the launcher. It is built from this repository's source by the
[Build and Release](.github/workflows/release.yml) GitHub Actions workflow when
a version tag is pushed, then submitted for signing. Nothing built outside that
workflow will be signed.

## Team roles

GD Quiet is maintained by a single developer, who holds every role:

| Role | Members |
|---|---|
| Committers and reviewers | [kodymcmonagle808-cmd](https://github.com/kodymcmonagle808-cmd) |
| Approvers | [kodymcmonagle808-cmd](https://github.com/kodymcmonagle808-cmd) |

Once signing is set up, every signing request will be approved manually before
the release is published. All team members use multi-factor authentication for
GitHub.

## Privacy policy

GD Quiet does not collect analytics or telemetry. Gameplay video, screenshots,
OCR text and audio never leave your PC. The program only contacts other
networked systems in these cases:

- **Update checks:** when you open GD Quiet, its launcher asks the GitHub
  Releases API whether a newer version exists and, if so, downloads it from
  this project's releases (checked against its SHA-256) before starting.
  Automatic checks can be turned off in Settings; updates then only install
  when you choose to.
- **Discord sign-in (optional):** only if you choose "Sign in with Discord",
  it signs you in through Supabase and syncs your saved levels (names, level
  IDs, thresholds, app selections and capture settings) to your own account so
  they can be shared between your PCs. Only you can access them. Sign out to
  stop syncing.
- **OBS overlay (optional):** runs a web server on your own PC only
  (`127.0.0.1`); other computers cannot reach it.
- **Server ping (optional):** only if you turn on "Ping Geometry Dash's server"
  on the Processing tab, it times a connection to `www.boomlings.com` (Geometry
  Dash's server) every 30 seconds. Nothing is sent.

The full details are in the [license and terms](installer/TERMS.txt) shown by the installer.

## License

GD Quiet is open source under the [MIT License](LICENSE).
