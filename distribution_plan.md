# Distribution plan — to 10,000 desktops

An instance is one installed Linux user profile running the launcher locally with the agents that user chose. Inference, credentials and transcripts stay with each agent. At scale the shared work is distributing launcher updates, tracking agent compatibility and helping users recover. A hosted service would need a separate capacity and trust model.

## 1 Reliable install and upgrade first

Today `setup` copies files into a live directory and can write the Hermes skill before validating the shortcut. A running launcher can stay on old code and GNOME Shell can keep an old extension until the next login.

Start this work alongside launcher PR 1. Complete steps 1–3 in PR 1a before changing any installed identifier in PR 1b.

1. **Capture the current install.** Extend `Shortcuts.test_installer` with a flat install, custom bindings, edited skill, autostart, voice environment, card receipts and a loaded legacy extension. Reproduce invalid-key, missing `uv` when voice is requested, disk-full and interrupted-copy failures. Validate requested features, dependencies, permissions, space, skill ownership and shortcut conflicts before writing.
2. **Stage and recover.** Lock concurrent installers, recheck preconditions and stage complete releases under `$XDG_DATA_HOME/<app>/releases/<version>`. Use a stable entry point, atomically switch one pointer and retain the last working build. Run headless tests and launch/import from the staged artifact in CI, outside the source tree, to catch missing modules.
3. **Journal external changes.** Track desktop entries, icons, autostart, shortcuts, extension files and any legacy skill changes. On recovery finish or revert owned changes without overwriting later edits. Preserve modified skills using `.launcher-checksums`. Keep mutable data outside release directories.
4. **Migrate only after recovery works.** Cover XDG configuration, data and state, including `hermes-launcher/completed-cards` and `hermes-launcher/voice`. Preserve the voice environment at a stable path or rebuild and verify it before switching. Migrate desktop and D-Bus IDs, toggle, selection and screen bindings, autostart and extension UUID. Maintain the legacy launcher path and app ID compatibility while the old Shell extension is loaded. Enable the replacement, request re-login and retire old bindings and UUID only after verifying the new path.

**Acceptance** — Interrupt every write boundary, retry and roll back. Verify one complete active build, one binding per intended action, preserved user data, working dictation, legacy Hermes card replay and safe index downgrade. Test before and after re-login. Never terminate a running turn to update. Show installed, running and Shell-extension versions separately.

## 2 Milestones

**Before 25 installs — predictable first use.** Apply [launcher §2.5](hermes_launcher_plan.md#25-terms-gate) before external testing. Provide `--doctor` and previewable export before GTK loads, even on startup failure. Report Python/GI, schemas and configured agents using PR 2 status codes and one remedy each. Align versions across artifact, About, diagnostics and ACP `clientInfo`. Publish signed per-user archives from clean tags with explicit updates, compatibility ranges and rollback instructions. Test the artifact in a GNOME VM with a live turn, changed paste target, lock, clipboard change, permission denial, cancellation during approval and disconnect after a tool. Two outside testers must independently install, configure, complete a turn, upgrade, roll back and uninstall using published instructions.

**Before 250 installs — survive bad sessions.** Enforce measured frame and queue limits, cancel isolation and unknown-outcome handling in launcher PR 2. Repeat its fault suite here with 1,000 scripted turns including resets. Require no orphan processes, cross-chat output or stuck controls and under 20% settled memory growth against a warmed baseline. Publish synthetic activation timings.

**250 to 10,000 — ship repeatably.** First managed channel: Fedora RPM or Flathub, per the packaging decision in the launcher plan. Flatpak needs `flatpak-spawn --host` (or bundled agents) to start host CLIs; opt-in shortcuts and agent setup stay per user. Static hosting or existing mirrors. Staged rings:

Enroll a fixed cohort of N profiles for each build. Hold each ring for at least seven days and assess the same seven-day window per profile. Count the first upgrade attempt once per profile per build. A repair or retry cannot replace a failure. Use one voluntary, previewed summary per enrollee. Reconcile submissions through the invitation roster separately from diagnostics, without exporting a machine identifier.

| Enrolled profiles | Evidence before widening |
| --- | --- |
| 25 invited | Observe every install and upgrade drill. At least 24 of 25 complete unaided. |
| 250 opt-in | ≥225 known upgrade outcomes with ≥99% success and ≥1,000 reported launches with ≥99.5% focused input readiness. |
| 1,000 | ≥900 known upgrade outcomes with ≥99% success and ≥5,000 reported launches with ≥99.5% focused input readiness. Rehearse withdrawal. |
| 10,000 | Promote the same tested build. Repeat smaller rings for each release. |

**Measure separately**

- **Focused input** applies to all profiles. An upgrade succeeds when the new build reaches focused input within 60 seconds of first launch without repair. Count installation failures as failures. For launch readiness count every reported launch attempt, including startup failures. Report warm focus p95 separately against the reference-machine target of <250 ms.
- **Agent readiness** applies to profiles with a configured agent. Record successful ACP `initialize` for the selected agent within 60 seconds of launch during an explicit check.
- **Real turn** applies to configured, authenticated profiles. Record completion of one user-initiated test turn separately. Never send a background test prompt.

Publish enrolled, reported, passed, failed, ineligible and missing/unknown counts per metric. Fix eligibility before the drill. Missing reports remain unknown. Rates use passed divided by known eligible outcomes (passed + failed). Launch rates cover reported attempts only. Pause above 10% unknown profiles per eligible cohort. Investigate agent failures separately and hold affected integrations for contract failures. For example, 223 passes and 2 failures among 250 enrolled means 99.1% of 225 known outcomes with 25 unknown.

## 3 Operating the release

**Privacy.** Keep counters local. Only export user-previewed summaries with versions, agent IDs and versions, eligibility, outcome codes, counts and coarse durations. Never include prompts, titles, paths, environment variables, raw stderr, clipboard, audio, screenshots or credentials. Seed synthetic secrets and reject any export containing them.

**Stop and recover.** Any data loss, unintended paste, permission bypass, credential exposure or disclosure stops promotion. Withdraw the artifact, publish recovery steps, verify the previous build, add a regression test and restart at 25. An agent release that breaks the contract suite is marked unsupported in the compatibility table until fixed.

**Done means** a second maintainer can release, diagnose and withdraw a build from the documented procedure, and users can switch agents or recover without handing over chat contents.

_Companion to [hermes_launcher_plan.md](hermes_launcher_plan.md). Installer recovery starts early. Optional Claude and registry work do not block verified releases._
