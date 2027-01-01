# Athena status

_Shared handoff log for every coding agent. Update it at the end of each session (see AGENTS.md → Handoff)._

**Current milestone:** M8, automation (cron and webhook triggers, MCP server, Automation UI): parts A–D shipped in #114. M7 (the AI assistant, §4.5) is done except part D stage 3 (see **Next**).

Finished work is in `docs/HISTORY.md` (read it only when needed). When you finish something, add a bullet there with the PR number and remove it below.

## In progress

- Linux root actions through the host password (SMB, NFS, runtimes, tunnels): PR open. Not verified: Fedora, sudo-rs, real tunnels.
- Cloudflare subdomains (`docs/specs/cloudflare-subdomains.md`): built and audited against a fake. Not verified: real account/tunnel, installed cloudflared service.
- Tests (`docs/specs/test-coverage.md`): `main` not yet confirmed green; check full server run (one Ubuntu run crawled). Next: part 2 (permission matrix).
- Container admin (`docs/specs/container-admin.md`): all 6 parts done. Not verified: Podman, Windows.
- Caddy takes Athena's port (`athena/front.py`): tried on macOS with a real Caddy on a spare port. Not verified: port 80 itself, Linux (systemd capability), Windows, a running tunnel.
- Caddy (#473) not verified: Linux, Windows, a real tunnel, WebSocket apps. Follow-up: translate `caddy` strings.
- Pentest pass 2 (jobs, headers, automation): PR open. Next: back up `users/`. Untested: backup/restore, update, HTTPS, tunnels, rclone.
- Multi-user (`docs/specs/multi-user.md`): follow-up: user assistant.
- Onboarding wizard: built; see HISTORY for what is unverified.
- i18n (`docs/specs/i18n.md`): in one PR; native review (all but pt-BR machine-made), stable API error codes, hard-coded-text lint rule.
- Network shares (#312 UI) + share-from-explorer (#317): built. Not verified: real sudo/UAC, real `rclone mount` + FUSE, real mounts.
- Self-update (`docs/specs/self-update.md`): all 4 parts done (part 4: backup first + interrupted banner). Not verified: Fedora, hand failure cases, real UI update (E2E smoke), real backup-then-update. Follow-up: CLI backup step and `--no-backup`.
- Backup (`docs/specs/backup.md`): parts 1–5 done. Not run against real runtime/volumes.
- HTTPS (`docs/specs/https.md`): all 4 parts done (#192, #196, #199, #203). Not verified: real Let's Encrypt/Cloudflare, trusting CA on real devices. Renewal state is in memory only. Follow-up: own-certificate upload.
- Agent orchestration (`docs/specs/agent-orchestration.md`): parts 1–3 done (#270, #272, #275). Next: acceptance trial with real issues.
- Windows E2E flake: `GET /api/containers` sometimes 500s under the service (`WinError 6`, see gotchas/windows.md).
- M7 D stage 2 follow-ups: nest delegate tool calls; warn on small Ollama context; phone waiting-question card below the plan bar.
- Dashboard: touch dragging on phone; app "update available" badge (`AppOut` lacks the field).
- Webhook app restart took 10 min; `GET /api/automation/jobs` hung (slow Colima).
- Agent tooling: after merge, run `node scripts/agents-setup.mjs` and `hermes mcp remove github`; approve the Hermes hook once.
- Not verified: Windows terminal (ConPTY + PowerShell) beyond CI's pty tests; container shell in WSL.
- Not yet verified for real: other Linux system managers' install/uninstall (dnf, pacman, zypper, apk; apt checked in Lima VM, see #26) and every Windows manager.
- Not verified in browser: compose variant picker (#109), cloud wizard (#97), remote cards (#92).
- Catalog smoke test (#169–#176): store apps installed on macOS arm64 (Colima); `smoke: skip` marks heavy ones. Next: `Catalog smoke` workflow (amd64/arm64).
- Tunnel follow-ups (#150): ngrok service files hold a `${NGROK_AUTHTOKEN}` placeholder; only a Cloudflare quick tunnel was tested.
- models.dev providers left out (SDK needed): watsonx, GitLab, SAP AI Core, gateways.

## Next

**0.1.0 dry run (in progress):** installers now fetch pre-release wheels (`fix/installer-prerelease-wheel-name`); without `--version` they fall back to the newest pre-release while no stable release exists (CI dry-runs against a fake release server). Installers set up Homebrew and PATH; fresh-Mac brew install runs in E2E `homebrew`; Windows PATH untested. Maintainer still to do: `prerelease: true` in `release-please-config.json` plus `Release-As: 0.1.0-rc.1` footer, merge the release PR, then `gh workflow run e2e.yml -f release_version=0.1.0-rc.1`.

**Release 0.1.0:** `docs/plans/release-0.1.0.md` lists every Must/Should item and the release checklist; decisions are recorded at its end (backup in, no 2FA, rc first). Work the Must items before new features.

M7 part D stage 3 (design §4.5 Parts): extras with outside services.
- Browser (#89): **blocked**. `pydantic-ai-harness[browser-use]==0.68.0` pins `browser-use` → `google-genai==1.65.0`, conflicting with `pydantic-ai-slim[google]` (`google-genai>=2.30.0`). Needs a harness release allowing `google-genai>=2.30.0`; then unpin `pydantic-ai-harness`. The toggle does nothing until then.
- Durable execution (D.6): turns run inside pgtask tasks against Postgres when `durable_execution_enabled` is on and `ATHENA_DURABLE_EXECUTION_DATABASE_URL` is set, checkpointing each model request and tool call; without them turns run inline as before. A real Postgres connection is tested; a crash/kill/resume flow isn't yet.
- Coding stack (D.7): foundation, file write/edit behind approval cards, shell behind `ShellGuard`, Code Mode done (see HISTORY). `Coder` from pydantic-ai-harness is not used: its unrestricted shell bypasses `ShellGuard`. Deferred: `ipython_code_mode`, `smart_search`, `macroscope`, `capability_creation`, `pydantic_ai_docs`.

Raspberry Pi fixes and features from the competitor review: `docs/plans/improvements.md`.

Later ideas (no milestone yet) are in `docs/design/milestones.md` → Backlog.

## Open questions

- None.

## Blockers

- None. The first release (release-please PR #3, `RELEASE_PLEASE_TOKEN` is set) is on hold: the maintainer merges it once every Must item in `docs/plans/release-0.1.0.md` is ticked. Agents: don't merge it or turn on its auto-merge
