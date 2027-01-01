# Spec: test coverage for bugs, permissions and logic

**Status:** Approved (2027-01-01) · **Milestone:** release 0.1.0 quality · **Design:** `docs/design/README.md`

## Goal

Find bugs without the maintainer clicking through every feature: wrong behaviour, permission
mistakes (Athena running as root, members reaching what they shouldn't) and broken pages.

## Non-goals

No promise of "no bugs". No real cloud accounts, Let's Encrypt, tunnels or hardware.

## Where we are

- Server line coverage 84% (macOS, 2027-01-01; not branch coverage, not measured for the web app).
  Lowest: `catalog/smoke.py` 36%, `tailscale.py` 43%, `containers/engine.py` 50%, `api/cloud.py` 54%,
  `assistant/tools.py` 54%.
- CI on `main` fails in all four server jobs.
- E2E: install, update, HTTPS, smoke, and one script per area for 8 areas (happy paths only).
  None for store, containers, automation, backups, users, network shares, remote access.

## Platforms

E2E runs on Linux (x64, arm64), macOS and Windows. Container steps only run on Linux.

## Design

- **Permission matrix** (server test): every route × signed out, member, admin, generated from the
  app's routes, so a new route without a declared rule fails.
- **Running as root** (E2E, Linux service): files, app data and logs get the intended owner and mode;
  a member can't leave their own folders (`..`, symlinks); the terminal and jobs run as the intended
  user. A second, non-root install checks that missing rights show a clear message, not a 500.
- **Logic** (server): stateful and failure-path tests for files, apps, backup/restore and jobs; API
  fuzzing from the OpenAPI schema.
- **UI flows** (E2E): the areas without a script, plus error cases in the existing 8.
- **Coverage gate:** measure in CI; it may not drop.
- **Security:** throwaway data only; `athena-test-*` names.
- **Dependencies:** `pytest-cov` and `schemathesis` (both MIT), recorded in `licenses.md` when added.

## Parts

1. Make CI on `main` green.
2. Permission matrix.
3. Root and non-root E2E.
4. E2E for the missing areas.
5. Logic and fuzz tests, coverage gate.

## Acceptance checks

Each part fails on a deliberately planted bug of its kind. Every real bug found gets a test.

## Open questions

- Should E2E block merges? Recommendation: not yet; make it block once it has been green for a week.
