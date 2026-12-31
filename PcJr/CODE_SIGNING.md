# Code Signing Policy

## Free Code Signing

Free code signing is intended to be provided by [SignPath.io](https://signpath.io/), certificate by [SignPath Foundation](https://signpath.org/).

> **Status:** Policy and CI integration prepared; pending public standalone `PcJr` repository verification and SignPath Foundation approval.

## License

PcJr is released under the **Zero-Clause BSD (`0BSD`)** license — see [LICENSE](LICENSE). All signed components are built from public open-source code with no proprietary binaries or commercial dual-licensing.

## Team Roles

- **Author / Maintainer / Approver:** Jim Balcomb (`@jbalcomb`)
- All commits signed into a release build originate from the GitHub repository and are built in GitHub Actions CI from tagged releases (`pcjr-v*`).
- Multi-factor authentication (MFA) is enforced on all maintainer GitHub and SignPath accounts.

## Build & Signing Process

1. Source changes are tested automatically via `.github/workflows/pcjr-dotnet.yml` (`dotnet test -c Release`).
2. Release artifacts (`PcJr-win-Setup.exe`, `PcJr-win-Portable.zip`, `pcjr.exe`, `PcJrService.exe`, `PcJrTray.exe`) are built strictly inside GitHub Actions from tagged commits (`pcjr-v*`).
3. Once SignPath Foundation approval is active, release signing requests are submitted via `signpath/github-action-submit-signing-request` and require maintainer approval before publication to GitHub Releases.

## Privacy Policy

PcJr does **not** transmit telemetry, analytics, or personal configuration to the author or any third party.

- Optional `ntfy` alerts are sent only to the server URL and topic configured locally by the user.
- Optional smart-home probes connect only to local/LAN addresses configured locally by the user.
- Local state and secrets stay on the user's machine (`%ProgramData%\PcJr` or `%APPDATA%\PcJr`).

## Reporting Security Issues or Suspicious Binaries

If you encounter a suspicious binary or security issue, please open a report via GitHub Security Advisories or Issues on the repository before running the file.
