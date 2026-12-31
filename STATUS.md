# beacon — Spec Coverage Status

Tracking status of the requirements declared in [`SPEC.md`](SPEC.md).
Maintained by `/sextant:spec-status`.

**Last audit:** 2026-12-11
**Spec version:** v3 (root-level, `SPEC.md`)
**Coverage:** 202 Covered, 21 Partial, 0 Missing/Contradicts.
2.0 moves per-session values into the Claude Code status line: STATUS-02
(the resolved URL as an OSC-8 link) and STATUS-03 (accumulated
deliverables) join STATUS-01, and STATUS-BAR-07 makes the `↗ code` editor
configurable, and STATUS-BAR-08 gives `↖ web` a click-time resolver plus a
user-command knob (its URL *handoff file* is what 2.0 retires, not the chip).
STATUS-BAR-02 drops `⇄ review`, whose whole feature went with it (CMD-16
retired, along with the `moor` / `anchor` soft deps that served it).
CMD-19/20/22 retire into a single CMD-18, which then retires itself: with no
mode command at all there is nothing left for `/release` and `/retro` to
collide with, and the skills that drive mode transitions were written against
the CLI from the start.
SKILL-01..03 retire with the skill itself: the plugin ships no
`skills/` tree, its two conventions moved into the `keep-session-labeled`
ambient rule (HOOK-10), and the freshness check they duplicated was always
`hooks/cli-freshness.sh`'s. CMD-25 (`/beacon:pause`) and CMD-26
(`/beacon:install-beacon`) are the two slash commands the retired `/beacon:beacon`
wrapper leaves behind, and CMD-13's `install-cli` subcommand folds into
CMD-08.

3.0 retires the iTerm2 status bar (STATUS-BAR-01..09) and Claude Code's
`statusLine` row (STATUS-05, and STATUS-01's wiring) for the status
panel, an always-on hooks module in the band above the prompt (STATUS-06..08).
HOOK-08c, which kept the status bar's branch chip current mid-turn, retires
with it. `beacon pick` and its zsh key (FOCUS-06, 08, 09) replaced the ⌘⌥
switcher keys (FOCUS-07, retired), and 3.0.1 retires them in turn, the status
order moving into the dashboard's own requirement (WIP-10); the sessions view drops its section headings
for one status-or-recency order (WIP-10, WIP-16 retired), and the contrast floor
(THEME-04) lands alongside. A declared mode moves into that band too: STATUS-09 draws it as
a ribbon in the mode's hue plus a label in Claude Code's footer, so RENDER-05
(the per-mode profiles, their backgrounds and watermarks) and THEME-02b (the
watermark slate) retire, THEME-02a becomes the ribbon hue table, and RENDER-07
keeps the one swap left, engagement's into the base profile, now named `beacon`.

The plugin version is **not** recorded here: the release workflow bumps
`plugin.yml` / `.claude-plugin/plugin.json` when a GitHub Release is published,
so a hand-written version in this file goes stale the moment CI runs.

The spec declares IDs in two forms — `**XX-NN.**` throughout, and `**[PERF-NN]**`
for the PERF block. Both are normative; a count that reads only the first misses
PERF entirely, which is what made the `PERF-01..04` row look sourceless.

A session resolves on **independent axes**, two of which were one `status`
field until 2.5.0. `activity` — `idle` / `working` / `blocked` / `error` / `background` — is what the hooks
observe, written several times a turn, and maps to the `idle` / `working` /
`blocked` colors that paint the tab (BADGE-09). `mode` — `pause`, `release`,
`retro`, `done`, or the default `dev` — is what a user or skill
declares, and owns two surfaces of its own: a tab glyph (`MODE_SPECS`, TITLE-06)
and the status panel's ribbon and footer label (`MODE_SPECS`, STATUS-09). `permission` is hook-observed like activity and reduces to one
distinction, plan mode (PERM-01).

The old single field merged `mode` and `activity` by priority, so the declared
value won and the observed one was discarded: a session in `release` or `retro`
could not report that it was blocked on the user. Splitting them makes
`release · waiting` representable, and the surface assignment is what keeps both
readable at once — with many tabs open only one *pane* is visible, so the tab's
two slots take one axis each. Nothing arbitrates between them, which is why no
requirement states a precedence.

The permission axis reaches those same two slots without a precedence rule
either, because it **re-routes** rather than ranks (PERM-02, TITLE-07): while a
session is planning it takes the color, and the attention signal that color was
carrying leads the glyph slot. Both axes still reach the tab, where ranking one
over the other would have dropped one.

**1.0 pivot (landed).** The 1.0 spec retired the iTerm2 marginalia overlay, the
`!` / `?` watermarks, the per-state dynamic profiles, `exclusive-configuration`,
and all background-image machinery, and added dashboard-driven session focus
(FOCUS, CLI-17). The code has converged: `focus` ships (`bin/beacon-iterm
focus`, the `POST /focus` route, the recorded `iterm_session_id` handle), color
is OSC `tab-color` on whichever profile the pane sits in, and the retired
surfaces are gone — `install_dynamic_profile` sweeps any beacon profile it did
not just write, keyed on what was written rather than on the list of past names
that had accumulated one entry per rename since 0.x. The mode profiles that
came back after it (`beacon-pause` / `beacon-release` / `beacon-done`, RENDER-05)
retired in 3.0 with the pane backgrounds they painted, so `beacon` is the one
profile left and the same sweep removes them and the old `beacon-dev`.

## Status by category

| Prefix | Covered | Status | Notes |
|--------|--------:|--------|-------|
| RES-01, 02, 04..07 (RES-03 retired) | 6 | Partial: RES-02 | Signal resolution model; RES-02 exposes each chained signal's provider wherever the value is exposed, since a resolved `task` can be byte-identical to `branch`; RES-06 resolves `mode` / `activity` independently with no chain between them (`read_mode`, `read_activity`), and RES-07 stores a mode's note *with* the mode as one tuple so it can't outlive what it annotates (`write_mode`) |
| PROV-01, 02, 05, 06 (no PROV-04; PROV-03 retired; PROV-02a retired 2026-12-11) | 4 | All Covered | Provider chains; PROV-02 folds a `/rename` into the task override (recency-wins); PROV-03 (the `status` chain) retired with the split — that chain *was* the defect; PROV-02a (the ` @ ` location marker, `beacon_location`) retired with its code once Claude Code's working-directory handling stopped it from appearing |
| PROV-07 | 1 | Covered | `url` chain; branch-slug match (`scripts/beacon` `_tack_url_for`); tier 0 the sibling-announced CR, recorded by `_read_announcements` off a `codes.bridgeai.anchor/cr.created` or `cr.updated` line, labelled by the announced `title` with the URL-derived `#<n>` beneath it, control characters stripped before storage (`_display_safe`, since the label reaches OSC-8), and scoped to the project root it was announced in (`_announced_cr_url`, `AnnouncedCrUrl`), or, from an anchor in no project, any root below it (`_announced_root_speaks_for`, `AnnouncedCrUnderAWorkspace`) |
| PROV-08 | 1 | Covered | `icon`: the discovered project favicon (`_discover_icon_at`), anchored at SessionStart; the override retired with OVR-05 |
| PROV-09 | 1 | Covered | Harvest Claude Code `/color` / `/rename` / `ai-title` from the transcript tail (`_read_cc_signals`); custom/ai-title feed the task chain, agent-color is sessions-view-only (WIP-13); wiped by HOOK-08a |
| PROV-10 | 1 | Covered | The opening command: the first prompt's typed skill or custom command, read off `UserPromptExpansion` and told apart from a later command by the first prompt's digest `UserPromptSubmit` records, in either hook order (`_record_opening_command`, `_is_first_prompt`, `OpeningCommand`), offered to the task chain below `ai-title` (`resolve`); wiped by HOOK-08a and HOOK-09 |
| HOOK-01, 01a, 02, 02a, 03, 03a..03g, 08, 08a, 08b, 09, 10, 12..18, 13a (HOOK-11 retired; HOOK-08c retired in 3.0) | 25 | Partial: HOOK-17 | HOOK-18 the off switches (`_switched_off`, `_subscribed`, checked per key in `_read_announcements` and on both `attention.released` paths) and C1 stripping (`_DISPLAY_UNSAFE_RE`), tests in `AnnouncedCrUrl`; Hook handlers; HOOK-02a reads the Stop payload's running `background_tasks` into `activity = background`, painted idle, with the count in `background` and an `⏳` tab lead in the dev cycle (`_running_background_tasks`, `read_background_count`, `BACKGROUND_TITLE_LEAD`, `ATurnEndedWithBackgroundWorkRunning`); HOOK-16 takes StopFailure, which fires in place of Stop on an API error, to `activity = error` with the type in `stop_error` (`read_stop_error`, `ATurnStoppedOnAnApiError`); HOOK-03g stores what a block waits on as the `pending-attention` value, `question` for `QUESTION_TOOLS` / `QUESTION_NOTIFICATIONS` and `permission` otherwise, with the late `permission_prompt` keeping the kind PermissionRequest named, and an `idle_prompt` clearing the marker first, since a rejected prompt interrupts the turn and an interrupt fires no hook (`read_attention_kind`, `BlocksRecordWhatTheyWaitOn`); HOOK-03f records no block for `idle_prompt` on an iTerm2 pane under the modern tab look, where Claude's `done` already shows the finished turn, and when it clears a stale block it sets `idle` and renders; HOOK-03/03b paint permission and idle identically — the sticky marker carries a constant, not the prompt type — while HOOK-03d reads the kind for the one decision that is not a paint: an `idle_prompt` on a stood-down session (STATE-15) records no block, since a parked pane sits at an idle prompt by definition and red would become its resting state, and when it clears a stale block it sets `idle` and renders (`cmd_hook`, `IdlePromptOnAStoodDownSession`); HOOK-03's Notification hook is wired unmatched and reads the kind from the payload's `notification_type`, so the attention allowlist (`ATTENTION_NOTIFICATIONS` — MCP elicitations alongside the permission and idle prompts; the teammate kinds stay out because they report another session's block, not this pane's) lives in the handler rather than in the wiring, which could only carry the kinds it named (`NotificationKindsAreReadFromThePayload`); HOOK-08a's fresh-start wipe also stamps `session_started_at`, the window STATUS-03 scopes acquisition to (`_wipe_session_for_fresh_start`); HOOK-09 disengages the pane on SessionEnd, handing the session name back to the interactive template *before* blanking the vars that template interpolates, with no profile swap since no mode paints the pane (`_disengage`); HOOK-10 emits the bundled ambient rules (`hooks/emit-rules.sh`, `keep-session-labeled`) at SessionStart; HOOK-11 retired with the `handoff` mode it was the only automatic writer of (STATE-14) — tack's session-close skill no longer moves the pane, and `_skill_invocation` / `SLASH_COMMAND_RE`, which existed for it alone, go with it; HOOK-12 hands a `claude` nested in a live pane its own bucket, keyed `claude-session:<id>` and marked `guest_of`, so a guest's SessionStart can no longer wipe the host's signals or repin its anchor, and a guest whose SessionStart had no terminal of its own makes no pane writes (`_pane_held_by_other`, `_claim_guest_bucket`, `_guest_seed`, `_guest_without_tty`, `ANestedSessionDoesNotTakeThePane`); HOOK-13 enters `release` off the release skill's invocation, resolved from both the `Skill` tool call and the typed slash command, and skipped when the mode is already held so a repeat cannot drop its note (`_invoked_skill`, `_enter_subscribed_mode`, `SKILL_MODE_SUBSCRIPTIONS`, `SubscribedSkillEntersItsMode`); HOOK-13a moves it to `done` on anchor's `release.created`, keeping the release's delivered link (`_leave_announced_mode`, `ANNOUNCED_MODE_EXITS`, `AnnouncedArtifacts`); HOOK-03e takes the same block from `PermissionRequest`, which arrives with the ask, where the Notification behind HOOK-03 is armed on a six-second unanswered-prompt timer that PreToolUse's `working` write outruns (`cmd_hook`, `PermissionRequestPaintsBlockedImmediately`); HOOK-08c republishes the branch slots alone from PostToolUse when the Bash command names a branch-moving git subcommand, so a push made early in a long turn stops painting `↑1` until Stop — gated on the subcommand because read-only git is most of what a session runs, and sharing one classifier with HOOK-08b so the two publishers cannot disagree (`_refresh_branch_chips_if_git`, `_branch_slot_pairs`, `MidTurnBranchRefresh`); HOOK-14 compares each installed entry point by the `scripts/beacon` **path** it reaches rather than a version string, which is what lets it see the `.zshrc` line and the profile buttons at all (`_pinned_surfaces`, `_freshness_drift`, `cmd_freshness`, `InstallFreshness`), and delivers the finding on `systemMessage` as well as `additionalContext` — the first is the only hook output Claude Code renders to the user, and the context it used to rely on reached only the model, which was free to skip it (`_freshness_banner`, `_freshness_summary`); HOOK-17 holds a review on anchor's `attention.requested` from Bash output and drops it on `attention.released` from any tool's response or from the output file a `<task-notification>` names (`_record_review_span`, `_carries_release`, `_release_from_task_notifications`, `AnchorAnnouncesItsReviews`) |
| PERM-01..02 | 2 | All Covered | Observed permission mode; PERM-01 records the `permission_mode` every hook payload names and reduces it to one boolean, plan or not, leaving a recorded value in place when a payload omits the field — entering plan mode is a keystroke between turns and fires no hook of its own, so the next hook of any kind is the observation point (`cmd_hook`, `read_planning`, `_is_planning`, `PlanModeAwareness`); PERM-02 keeps it off every terminal surface, publishing it to the sessions view alone (`wip` state cell, the dashboard's `plan` tag) — colour is the only pre-attentive channel and answers urgency alone, the glyph slot holds the declared mode, and a row has the width for a word that a tab does not (`test_planning_leaves_the_tab_colour_to_the_activity`, `test_planning_leaves_the_tab_glyph_to_the_mode`) |
| OVR-01..04 (OVR-05 retired) | 4 | Partial: OVR-04 | User overrides, now only where a provider chain sits beneath them (`VALID_FIELDS` = `project`, `task`) — which is what the `override.` prefix means; the `url` and `icon` overrides retired, neither carried by any live session across three months of state |
| STATE-01, 02, 04, 06..13, 15..17 (STATE-03, 04a, 05, 14 retired) | 14 | Partial: STATE-13 | Declared modes; STATE-01 takes modes only and rejects an activity value (`cmd_status`, `ActivityHasNoOverrideTier`); STATE-02's note rides the mode as one tuple and no longer claims recall context — that is `latest_turn`'s job (WIP-11); STATE-03 + STATE-05 retired: the pause-time identity freeze, which auto-resume then *preserved*, pinned a session's project/task above every provider forever (live state held tasks pinned to branches long since left); STATE-04a retired: its natural-language pause matcher authored zero of the notes on disk across three months, and its `brb` / `stepping away` triggers had come to mean the opposite thing; STATE-08 is the `retro` synonym for `status retro`; STATE-09 is the `done` mode (`cmd_done`, no snapshot, no auto-resume); STATE-10 is `pause --clear-screen` (`_cli("clear-screen")`, `cmd_clear_screen` in `bin/beacon-iterm`); STATE-11 is the `release` synonym (`cmd_release`); STATE-12 suppresses the task while `done`, now keyed on `mode` directly rather than on a value of the merged field (blanked in `resolve`, `test_done_suppresses_task_keeps_project`); STATE-13 makes the **mode name** the shared vocabulary across CLI, sessions view, glyphs, and profiles (`MODE_SPECS`, keyed by it); STATE-14 retired: `handoff` sat one turn of auto-resume away from `done`, and the phase it named is what `done` already says, leaving `AUTO_RESUME_MODES` a single member; STATE-15 puts the halted/active split on `MODE_SPECS` as `stood_down` (true for `pause` and `done`) so no call site names those two by hand and a later mode answers for itself — TITLE-05a and HOOK-03d read it, and reached the same pair independently (`_mode_stood_down`, `StoodDownIsDeclaredByTheMode`); STATE-16 parks an idle or blocked dev-cycle session past the auto-pause window (`_park_target`, `_park`, `_park_note`), STATE-17 warns at SessionStart and in `doctor` when no `serve` runs it (`_AUTO_PAUSE_BANNER`) |
| CMD-01..09, 13..15, 17, 21, 23..34 (incl. 08a; gap 10, 11; CMD-12, 16, 18, 19, 20, 22 retired) | 27 | Partial: CMD-01, 13, 15 | CMD-01 `show` reports each chained signal with its provider plus the two axes (no provider — one writer each); CMD-15 `json` now satisfies its own contract, emitting every signal with a provider, `mode` as a nested `{name, note}` tuple, and `activity` — the `task` + `task_provider` pair chris-peterson/anchor#2 was parked on; it drops `status`/`description` with no aliases, since a `status` alias would have had to re-merge the axes and hand every consumer the defect back; CMD-24 is `drop <ref>`, which takes one deliverable off the status-line row and remembers the removal in `deliverables.dropped` so route re-reads don't restore it (`cmd_drop`); CMD-08 install writes the base + mode dynamic profiles and takes the `--dir` that came off the retired `install-cli` (`cmd_install`); CMD-13 now specifies the wrapper `install` writes rather than a subcommand of its own — `install-cli` ran install's first two steps and was what the drift nudge named, which left the version-pinned `.zshrc` source line unrefreshed; CMD-25 is `/beacon:pause` (`commands/pause.md`, user-invocable only) and CMD-26 is `/beacon:install-beacon` (`commands/install-beacon.md`), the only door to the newly-installed plugin root, named by `hooks/cli-freshness.sh`; CMD-16 retired in 2.0 with the branch-review feature (chip + `beacon review` subcommand + the moor/anchor soft deps); CMD-18 (the `/beacon:session-mode` shim CMD-19/20/22 folded into in 2.0, issue #23) is itself retired — its one live clause was staying model-invocable for a skill caller that never materialized, since a skill reaches `beacon release` in one shell call; CMD-21 is `data-dir` (renumbered 2026-07-06 from a duplicate CMD-16), now a contract for env-less callers rather than the shell's path to it; CMD-27 is `shell-init` (`cmd_shell_init`), the one zsh-sourceable block carrying every source-time value `shell/beacon.zsh` needs — the shell caches it and regenerates only when the script, the data-dir pointer, or the user config is newer, so a new terminal spawns no interpreter in the steady state; CMD-23 is `refresh-iterm-profiles`, the profile-only re-render that applies a changed button label, a moved interpreter, or a GUI-edited profile (`cmd_refresh_iterm_profiles`) — renamed off the `install-*` prefix, which now means the bootstrap only; it is never a first-install step, since `install` calls the same `install_dynamic_profile` renderer; both call sites now check that iTerm2 will *load* what they wrote (`_render_shadowed_warning`) rather than reporting the write alone — a render that writes five files and reports five files, while iTerm2 skips every one, reads as success from the command's own output — and `--remigrate` is what clears it, invoking CLI-19's re-arm of iTerm2's own migration (`REMIGRATE_COMMAND`, named by the refusal, the install step, and the doctor row alike), opt-in because it costs an iTerm2 restart; CMD-28 is `layout` (`cmd_layout`), the plugin front door for CLI-18's app-wide layout audit: `beacon` is the only interface a user is expected to type, and the CLI is told which name to advertise (`BEACON_LAYOUT_COMMAND`) so its own advice, `install`'s drift line, and the docs all name `beacon layout` — it stays separate from CMD-23 because the two write disjoint things and only the app-wide half needs an iTerm2 restart, leaving CMD-23's no-advisory clause intact; CMD-29 is `doctor` (`cmd_doctor`), the front door to DIAG — install and environment checks plus the recorded error log, exiting non-zero so it can gate a health check; CMD-30 marks `--version` `-dev.g<short-sha>` (plus `.dirty`) from a working tree (`_version_display`, `_is_dev_install`) — a git dir is present in exactly one of the two copies, and without the marker a released and an unreleased beacon of the same number read alike, and `-v` is its alias; CMD-31 is the `task` / `project` shorthand for the corresponding `set` — the two fields a session relabels while it works, typed from an ambient rule on nearly every session, which is why they carry a shortcut the other override fields do not (`cmd_task`, `cmd_project`); CMD-33 `block <target>` / `unblock` hold a review its caller opened outside Claude Code as kind `review`, which only an `attention.released` reaching a tool response or a finished task's output file clears among the tool and prompt hooks, and a Stop with nothing running, a fresh start, disengagement, and the sweep drop (`cmd_block`, `read_review_block`, `REVIEW_KIND`, `AReviewBlockHoldsTheSession`); CMD-34 `link` keeps the session's own links (`cmd_link`, `read_session_links`, `ASessionCarriesItsOwnLinks`); CMD-08a `install --skip-layout` is the trial path (`cmd_install`'s `layout_step`, `just trial-on`), CMD-32 `config` covers every managed setting through `stack-order` (`cmd_config`, `_stack_order`) |
| WIP-01..15, 17..23 (incl. 18a, 18b; WIP-16 retired in 3.0) | 24 | Partial: WIP-07, 10, 17, 19 | Cross-session introspection / export; WIP-06 `prune` sweeps the per-pane cache (`cwd-*`, `engaged-*`, and the `url-*` files 2.0 retired) on the same `--since` cutoff as state, by each file's own mtime since the pane GUID isn't recoverable from a session hash (`_prune_cache`), and the same sweep now also runs unprompted at SessionStart behind a once-a-day stamp (`_sweep_stale_state`, `_prune_state`, `cache/last-prune`, `AutomaticStateSweep`) — as a verb alone it went unrun, so turn text accumulated for every pane ever opened; running it from a hook is what put it under PERF-01's scan discipline, so `_prune_state` resolves activity through `_session_mtimes`' single pass and both sweeps read their directory a fixed number of times whatever the session count (`test_sweep_cost_does_not_grow_with_session_count`); WIP-01 emits `focusable` (FOCUS-03) + `icon` (PROV-08) + `latest_turn` (WIP-11); WIP-08 is the `/icon/<hash>` serve route; WIP-09 emits the session→tack bound `tacks` (route-qualified, existing/emerging), filled in from the route document since summary / status / refs are all mutable after the binding fires; WIP-02 takes the route from tack's own `session.started` / `session.ended` announcements (`announced.route`, stamped with the Claude session id it was announced for) and asks `tack tree <slug> --json` what that route currently holds — the route-file scan and the pin / branch / project-name guesses it replaced are gone, along with `TACK_HOME` (`_bound_route_record`, `_route_doc_for`, `_bound_tack_records`, `AnnouncedTackRoute`); WIP-10 is the bundled reference dashboard `serve` hosts at `/` (`dashboard/index.html`), one list with no headings in WIP-10's status or recency order behind a `sort` switch that lights the order in force, remembered in localStorage, the parked and finished below a rule on a darker ground in the status order, and a waiting session never tucked into a stack (`byOrder`, `statusRank`, `setOrder`, `stoodDown`, fed by the record's `mode.stood_down`); WIP-11 is the auto-derived `latest_turn` (human prompt / agent reply), written at hook time, ellipsized to card width by the dashboard; WIP-01 carries `mode` as the same nested `{name, note}` tuple CMD-15 emits, so beacon's two published payloads describe the value identically (`_record_mode` is the one accessor the sessions-view renderers read it through); WIP-12: every sessions-view consumer shows *every* axis it has a value for — the dot carries `color_state`, the mode carries its own glyph, and the text views render `plan·release·blocked` (`_wip_state_cell`), since a session blocked on the user is blocked whatever mode it declared and whatever it is permitted to do; a consumer classifying a session as blocked reads `activity` / `pending_attention`, not the `color_state` a planning session spends on the other axis (`blockedOnUser` in `dashboard/index.html`); WIP-13 emits `agent_color` (sessions-view identity pill only, never painted); WIP-14 persists `latest_turn_full` + serves it at `GET /turn/<hash>` for card expansion; WIP-15 collapses same-project sessions into a z-stack (newest front, raise on demand); hovering or tab-focusing a tucked card brings the whole card forward in place, replacing the floating task+turn tooltip — a partial re-rendering of a card the reader can simply be shown (it comes forward in place because the ~11-13px peek means translating it would move it out from under the pointer and oscillate); WIP-16 retired in 3.0: route-group headings split the status order into one list per group; WIP-17 gives moded cards the ribbon's treatment (a tint in the mode's `band` hue, no watermark; `/mode-bg/<mode>` retired with the pane marks) on `mode` while the dot and accent bar answer to `color_state`, so a moded session that goes `blocked` keeps its treatment *and* turns red; it stays out of the attention band because the band's glow would paint over the tint, the one place besides its glyph the mode is legible, not because the mode outranks the signal; WIP-18 is the service-wide access model every route now carries — loopback `Host` plus a loopback-or-allowlisted `Origin`, and `Access-Control-Allow-Origin` echoed only for an origin that passed (`do_GET`, `_cors_origin`, `_send_cors`, `_allowed_origins`, `ReadRouteAccessTest`) — which the reads previously had no part of, answering `*` to any page with the transcript-derived turn text of every session on the machine; WIP-18a records each refusal to the DIAG-01 log as `serve.origin` or `serve.host`, once per distinct value per process, so a dashboard that reads as a dead feed has an entry naming the origin to allowlist rather than only a silent refusal (`note_refusal`, `_ADVICE`); WIP-18b answers a CORS preflight under the same access model as the request it precedes, since a preflight refused is the request refused (`do_OPTIONS`); WIP-19 is the tab stack, the document picture-in-picture window — always-on-top, the dashboard's own sessions in its order, with its rule and its order control, stacked in one column, each tile drawn as that session's status panel in the terminal's ground (the mode's ribbon, the head row with chip `go` / web / code buttons that invert whole, and instant tooltips, and the status lines with bold dashed-underlined refs), a click on the head showing the latest turn as Markdown so links read as labels; a parked or finished tile folds to one dimmed line (`dashboard/index.html`: `toggleTabStack`, `renderPip`, `loadPanel`, `buildPipRow`, `updatePipRow`); WIP-22 is `GET /panel/<hash>`, the band's own read scoped to the named session (`_panel_for`, `_status_panel_payload`, `PanelRoutesTest`); WIP-23 is `POST /open`, the band's two buttons run against the session's anchor with no command or path from the request (`_open_for_session`, `OPEN_VERBS`); WIP-20 renders the expanded turn as the Markdown it was written as, escaping the text before formatting and admitting a link only for `http`/`https`/root-relative/fragment — the turn is transcript-derived and reaches the origin holding every session's text, so the escape is the control, and it is the deliberate opposite of WIP-11's marker-stripped excerpt (`renderMarkdown`, `renderInline`); WIP-01's record carries a held review as `review` `{target, skill}` and `kind: review` (CMD-33); WIP-21 runs the idle sweep once a minute inside `serve`, logging `serve.park` per failure (`_run_idle_sweep`) |
| WATCH-01..02 | 2 | All Covered | Live person-facing recency feed |
| DUMP-01..04 | 4 | All Covered | `export` / `import` full-fidelity per-session state backup (`_export_payload`, `cmd_export`, `cmd_import`); versioned JSON envelope, gzip optional, mtimes preserved (DUMP-03), hex-hash + path-traversal guard on import; DUMP-04 treats the dump as sensitive (raw payload is the product, not shape-only) |
| DIAG-01..08 | 8 | Partial: DIAG-04, 05 | Error log + `doctor` (`log_error`, `read_error_log`, `_doctor_checks`, `cmd_doctor`). DIAG-01 records swallowed external-command failures as JSONL at `<DATA_DIR>/logs/errors.log`, keyed on non-zero exit as well as raised exception — the render CLI reports a failed iTerm2 operation the first way, which is how a broken `set-name` went a whole session unnoticed; DIAG-02/03 keep each record single-line and under `PIPE_BUF` for atomic concurrent appends and trim the file to its tail; DIAG-04 scopes recording to shelled-out failures so ordinary absences don't bury real ones; DIAG-05 probes the data-dir pointer, state dir, wrapper, the entry points still reaching the loaded plugin root (HOOK-14's check on demand — the row names which path is pinned, where the SessionStart banner has room only to say that one is), status line, and — where the adapter applies — iTerm2 install/run state, the dynamic profiles, whether iTerm2 is still *loading* those profiles rather than holding saved copies that shadow them — 3.7.0 reads an `Is Dynamic Profile` key where 3.6.x read a `Dynamic` tag, so a profile saved before the upgrade takes the Guid its own file declares and the loader skips the file (`_doctor_profiles_shadowed` / `_iterm_prefs`, gated on the one-shot migration iTerm2 records, since on an older iTerm2 the key's absence carries no finding), and whether this session's recorded pane handle still resolves through Apple Events (reporting a handle that is not a session id by shape rather than quoting it, since the report lands in a terminal); DIAG-08 keeps an adapterless box healthy rather than failing |
| COLOR-01 | 1 | Covered | `--color` + `NO_COLOR` / `FORCE_COLOR` precedence |
| FOCUS-01..05 (FOCUS-07 retired in 3.0; FOCUS-06, 08, 09 retired in 3.0.1) | 5 | All Covered | FOCUS-07 retired: the profile writes no Keyboard Map, so a rewrite drops the ⌘⌥ keys an earlier install left (`ProfileBindsNoKeys`), and HOOK-14 and `doctor` stopped reading a baked path out of it; FOCUS-06, 08, 09 retired with `beacon pick`, `/beacon switch`'s pane, and ⌘K, and the layout's `GlobalKeyMap` row now takes 3.0.0's ⌘K binding back (`RETIRED_PICK_KEY_ENTRY`, the `retire` row in `bin/beacon-iterm`, `test_the_retired_cmd_k_binding_reads_as_drift`); Dashboard focus: `POST /focus` route + `_focus_session`, `iterm_session_id` handle (FOCUS-02), `focusable` in payload (FOCUS-03). FOCUS-02 now also constrains the handle's *shape*, established once at the read boundary (`_read_iterm_handle`) so a value that fails it is no handle to every consumer at once — `focusable` cannot advertise one `/focus` would refuse (`ITERM_GUID_RE`, `_record_focus_handle`, `ItermHandleGuard`); `_iterm_session_reachable` re-checks at the AppleScript boundary and `doctor` reads the raw value deliberately, being the one consumer whose job is to report that it is malformed; FOCUS-04 is now WIP-18's model plus the body drain a mutating route's rejection needs; FOCUS-05 is `beacon focus <hash>` over the same `_focus_session` (`cmd_focus`, `FocusByHash`) |
| FORGET-01..03 | 3 | All Covered | Dashboard forget: `forget <hash>` CLI + `POST /forget` route → `_forget_session` (FORGET-01), hex-hash guard (FORGET-02), the same WIP-18 + body-drain model `/focus` carries (FORGET-03); tests in `ForgetTest` |
| PERF-01..04 | 4 | Partial: PERF-01, 02 | Session-scan cost scales with emitted, not total sessions: `_session_mtimes` single dir scan, `_branch_for` per-cwd memoization, two-phase `collect_sessions` (cheap resolve → dedup → window → branch-fill), `wip --timing` (PERF-03); `test_branch_probe_memoized_per_cwd` |
| CLI-01..03, 06..12, 14..22 (incl. 18a, 18b, 18c, 18d; gap 13; CLI-04/05 retired) | 23 | Partial: CLI-22 | CLI-15 is `set-name`, the Apple Events title path (`cmd_set_name` in `bin/beacon-iterm`) — the id was reused for it when the spec moved to the root, the third of the three live reuses below; CLI-16 is the `--help` usage table; CLI-17 `focus` via osascript (`cmd_focus` in `bin/beacon-iterm`); CLI-18 is `configure`, one of the two paths that write an iTerm2 preference — explicit, user-invoked, quit-write-relaunch (`cmd_configure`), never reachable from a hook or render; its nine audited settings are a spec table (`RECOMMENDED_LAYOUT` in `bin/beacon-iterm`), including `CompactMinimalTabBarHeight` — the per-tab height iTerm2 3.7.0 gives a Minimal side strip in place of `DefaultTabBarHeight`, whose 38pt default clips line 2 of the label — and `TabStyleWithAutomaticOption = 5` — `TAB_STYLE_MINIMAL` in iTerm2's own enum, read from the enum because the Theme popup's item order is not it, adding `HideTab=0` (iTerm2 hides the tab bar at one tab per window, taking the whole per-pane signal with it) and moving `StatusBarPosition` to `0` (the bottom of the pane is where Claude Code renders STATUS-01); CLI-18's running check asks iTerm2 through Apple Events rather than `pgrep -x iTerm2`, which never matches it (macOS matches `-x` against the full executable path) — the false negative inverted the one branch the orchestration turns on, writing into a live iTerm2 that then restored the old values on quit, and the detached helper polled the same way; the audit now also qualifies an aligned reading while iTerm2 is running, since `defaults read` answers from a plist the running app will overwrite from memory; the detached helper's log is created by `mkstemp` (exclusive, 0600, path printed) rather than at a guessable name in the temp dir, which another local user could pre-create as a symlink for the truncating open to follow (`_configure_write`, `test_helper_log_path_is_unpredictable_and_owner_only`); CLI-19 is `remigrate-profiles` (`cmd_remigrate_profiles` in `bin/beacon-iterm`), the other writer, and it writes one boolean: iTerm2 3.7.0 reads an `Is Dynamic Profile` key where 3.6.x read a `Dynamic` tag and ships a one-shot migration for the gap (`ITAddressBookMgr` init, iTerm2 issue 12806), so a run that left a profile unflagged has closed a gate that never reopens — clearing `NoSyncMigratedDynamicProfileTagToFlag` re-arms it and iTerm2 repairs its own profiles on the next launch. beacon deliberately does not write `New Bookmarks`: doing iTerm2's job there is destructive where one boolean asks. Shares CLI-18's orchestration (`_run_after_quit`, factored out of `_configure_write`); CLI-18a takes the tab-label font size as `--tab-font-size` and derives both tab-height keys from it (`_tab_height`, `_sized`, `test_tab_height_follows_the_font_size`), since iTerm2 hangs line 2 below the tab's center by fixed offsets tuned for 11pt and no fixed height suits every size; the plugin passes `tab.font_size` from the user config (`_layout_args`); CLI-18b adds `--tab-vertical-padding` to both tab-height keys twice over, so a tab can be a larger click target without larger text (`_tab_height`, `test_vertical_padding_grows_the_tab_and_not_the_text`), passed from `tab.vertical_padding`; CLI-18c swaps the `ShowPaneTitles` row to `1` and adds `ShowPaneTitlesEvenIfOnlyOnePane = 1` given `--pane-title-bar on`, the title bar being where a pane carries its close button (`_PANE_TITLE_BAR_ON`, `test_pane_title_bar_turns_on_the_bar_for_every_pane_and_nothing_else`), passed from the top-level `pane_title_bar`; CLI-20 is `reset-layout`, which reports every app-wide pref beacon renders through that carries a value — grouped by the surface it reaches — and clears them to iTerm2's own defaults given `--write`, so the recommendation can be audited from a machine that is not already holding its gaps shut (`RESET_FAMILIES`, `cmd_reset_layout`, `ResetLayoutToStock`); CLI-21 `--tty` refuses anything but a character device the user owns (`bin/beacon-iterm` `_use_tty`), CLI-22 `configure --defer` queues drifted settings for iTerm2's next quit (`_configure_defer`); CLI-03 unsets a var when its value is omitted (`cmd_uservar`, `RichLayout.test_unset_sends_no_value` in tests/test_rich_tabs.py); CLI-18d `--rich-tabs on` leads with `Default Bookmark Guid` = `BEACON_PROFILE_GUID` and drops `_SESSION_NAME_KEYS` (`_RICH_DEFAULT_PROFILE`, `RichLayout` in tests/test_rich_tabs.py), passed from `tab.rich` and carried by `_layout_flags`; CLI-20 leaves `Default Bookmark Guid` out of `RESET_FAMILIES` (`test_the_default_profile_survives_a_reset`) |
| BADGE-01..07, 09, 09a, 11..16 (BADGE-08, 09b, 10 retired) | 15 | All Covered | Badge text + color + engagement; BADGE-09 maps `activity` to the three activity colors and no mode reaches it (`ACTIVITY_TO_COLOR_STATE`, `COLOR_PALETTE`); BADGE-09a keeps only the `pending-attention` clause — the mode clause above it is exactly what suppressed the interrupt signal; BADGE-10 retired with the per-mode color (a paused session now reads by its `⏸` glyph and the status panel's ribbon instead); BADGE-11 leaves the badge *text* undecorated — the mode's marks live on their own surfaces; BADGE-15 is **not** the retired watermark — the id was reused for the opt-in badge gate (off by default, `"badge": "on"` in the user config, read via `config-get` at all three paint sites); BADGE-09b retired with the colour it claimed — the permission axis paints no terminal surface (PERM-02), since colour is the only pre-attentive channel and spending it on anything but urgency costs the one signal that must read across every tab at once; BADGE-09a's second condition is a held review (CMD-33), which forces `blocked` while the activity reads `background` (`_color_state_for`); BADGE-16 `badge <text> [--color]` holds a caller's literal label over the BADGE-15 toggle (`cmd_badge`, `_badge_literal`) |
| TITLE-01..06, 08 (incl. 05a, 05b, 06a; TITLE-07 retired) | 10 | All Covered | OS window title via the iTerm2 session *name* (Apple Events `set-name`; profile `Allow Title Setting: false`); TITLE-01 interactive panes fall back to the cwd (`beacon_title` = project else cwd); TITLE-02 records that iTerm2 implements the session name as a session-scoped override of the session's copy of the profile `Name` key (§6.10 caveat 7), so an engaged pane reads its profile name back as the raw template while `set-profile` still matches; TITLE-04 one-shot re-assert on the first turn boundary reclaims the title from the shell's backgrounded launch write, and disengagement returns the name to `beacon_title` ahead of blanking the badge user vars, since the shell's own write never re-runs (`test_name_handback_precedes_blanking_the_title_vars`); TITLE-05 is the two-line tab label (`TITLE_FORMAT`, `<b>project</b>` over the indented `beacon_task_nl`), whose line 1 doubles as the single-line OS window title; TITLE-06 leads line 1 with the declared mode's glyph via `beacon_title_prefix` (`MODE_SPECS` — `⏸` `🚀` `📋` `🏁`), which is the mode's *only* cross-tab surface now the tab color reports activity; until 2.5.0 only `paused` marked the title, leaving four of five modes legible from another tab by color alone; TITLE-05a gives a stood-down mode's note line 2 in place of the task, the note's only cross-tab surface — the status line it otherwise relies on exists solely in the focused pane, and a halted session has no live task to displace (`resolve`, `StoodDownModeNoteOnLineTwo`); TITLE-06 now also covers the dev lead — a space rather than a mark, so every label starts in the same column while the default stays the absence of a declaration and the rare marks keep their salience (`DEV_TITLE_LEAD`, `TitleLeadIsConstant`) — and the marks the color can't carry: `❓` / `🔒` for a block of known kind, ahead of a declared mode's glyph (`BLOCKED_TITLE_LEADS`, `ABlockedTabShowsItsKind`), and `⏳` for background work in the dev cycle; TITLE-07 retired one release after it landed, having existed only to carry the attention signal the retired BADGE-09b displaced from the colour channel; TITLE-05b renders line 2's markdown emphasis and escapes the rest (`_title_markup`, `_emphasize`), TITLE-06a indents each line per tab style or `tab.indent` (`TAB_INDENT_LINES`); TITLE-08 is the opt-in rich label behind `tab.rich` (off by default): the template's `Tab Content Lines`, `Show Rich Tab Content` cascaded by `install_dynamic_profile`, `beacon_label` / `beacon_task_line` in one `uservar-batch` with an empty dev lead (`_apply_rich`, `RICH_DEV_TITLE_LEAD`), `beacon_label` unset on disengage, and no `set-name` / `set-profile` in the plugin or the shell (`_BEACON_RICH_TABS`); covered by `RichTabLabel`, `RichProfile`, `RichLead`, `RichTaskLine`, `RichConfig` in tests/test_rich_tabs.py |
| STATUS-BAR-01..03, 05..09 (gap 04; all retired in 3.0) | 0 | Retired | The iTerm2 status bar is gone (§4.4): no `Status Bar Layout` in `iterm/profile.json.template`, no chip publishing in the plugin or `shell/beacon.zsh`, no cwd handoff file. Its branch colors moved to the status panel (THEME-03), its button commands to `buttons.<name>.cmd` (STATUS-08) |
| STATUS-01..04, 06, 08..11 (incl. 01a; 05 retired in 3.0; 07 retired in 3.0.1) | 10 | Partial: STATUS-01, 03 | The status panel's lines (`_status_lines`, answered by `cmd_status_panel`): STATUS-01 one line per class, dropping the mode note from line 1 for a mode with a ribbon (`_status_lines(mode_note=)`), the band's read, with `install` removing a 2.x `statusLine` that runs `beacon statusline` (`_retire_statusline`, `StatuslineRetirement`) and `doctor` warning while one remains (`_beacon_statusline_wired`); STATUS-01a the note's emphasis; STATUS-02 the resolved URL as an OSC-8 link from persisted `resolved.url`, never re-resolved, with PROV-07's location tiers for a pre-session delivery (`_location_url_at`); STATUS-03 the accumulated deliverables, scoped to one Claude session, with *Expansion*, *Dependencies* and *Conflicts*; STATUS-04 a held review's target; STATUS-05 (the heartbeat that emptied the row) retired with the row; STATUS-06 the always-on hooks module (`hooks/status-panel.tsx`), its head row from `beacon status-panel` (`_status_panel_head`, `TheStatusPanelDrawsThisSession`, `tests/status-panel.test.tsx`), its SGR roles carried through (`segmentsOf`); STATUS-08 the buttons' commands (`_button_cmd`, `cmd_open_url`, `cmd_open_code`, `CustomizableButtons`, `ConfigurableCodeButton`, `OpenUrlCommand`); STATUS-09 the mode ribbon and footer label from the head's `mode` (`_status_panel_mode`, the `ribbon` tree and the `SessionMode` hook in `hooks/status-panel.tsx`, tested in `tests/status-panel.test.tsx`), the panel polling on while collapsed so the label stays current; STATUS-10 the `/clear` button in `done` (`clearSession`, the `STATUS-10` tests in `tests/status-panel.test.tsx`); STATUS-11 the session's own links on the head row (`_status_panel_head`'s `links`, the `STATUS-11` tests in `tests/status-panel.test.tsx`; the dashboard tile's are untested); STATUS-01a closes the note's emphasis with `22` / `23` rather than `0` (`_EMPHASIS_SGR`); STATUS-03's `stack_order` `top` reading (`_stack_order`) and same-named-project prefixes (`_row_project_labels`) match the spec's worked example |
| RENDER-01..04, 06, 06b, 06c, 07 (RENDER-05 retired in 3.0) | 8 | All Covered | RENDER-04: OSC `tab-color` (+ `badge-color` when enabled) for the activity state, always an overlay — neither a color nor a mode change swaps a profile; RENDER-05 (each mode's own profile, background and watermark) retired when the mode's in-pane cue moved to STATUS-09's ribbon; RENDER-07: the engagement swap into `beacon`, taken on the first render and whenever the snapshot records another profile (a 2.x `beacon-dev` or mode profile), then re-emitting the wiped OSC (`apply`, `ModeSwapsProfile`); RENDER-06: iTerm2's own alerts follow the parent profile unless `config iterm-notifications` writes `BM Growl` / `Send Terminal Generated Alerts` into the `beacon` profile (`ITERM_ALERT_KEYS`, `ItermNotificationsFollowTheUser`); RENDER-06b: Claude's OSC 7501 status follows `tab.look` through `env.CLAUDE_CODE_DISABLE_TERMINAL_TITLE` (set for legacy, unset for modern); `install` leaves a value it would change, `config tab.look` writes it, `doctor` reports a mismatch (`_sync_claude_status`); RENDER-06c: with `tab.rich` on, `install` and `doctor` report the key instead and write nothing (`_claude_status_off`, `ClaudeStatusReportsReachTheTab` in tests/test_rich_tabs.py); RENDER-07's swap is skipped on a rich tab (`RichTabLabel`) |
| TAB-01..05 | 5 | All Covered | TAB-01: OSC `tab-color` carries the resolved color state and nothing else (`_color_state_for`) — no mode reaches it, which is what lets a moded session still report that it needs the user; the state is `activity`'s except while plan mode holds the channel (BADGE-09b). TAB-04 paints that state's hue under a per-state area weight (`TAB_MUTE`, `_tab_hex`, `_mute_hex`, `TabAreaWeighting`), because Minimal (pinned by CLI-18) fills the whole tab with it; the badge keeps the unweighted hue, being small and over terminal output. Weighted per state rather than globally: uniform dimming calmed the strip and flattened it, and the measured ladder ran backwards beforehand (`working` 8.37 contrast vs `blocked` 4.54). TAB-05: `tab.look` picks `modern` (default; `MODERN_TAB_FILL`, dark fills Claude's status text reads on, no weights) or `legacy` (TAB-04's weights) in `_tab_hex` |
| THEME-01, 02, 02a, 03, 04 (THEME-02b retired in 3.0) | 5 | Partial: THEME-04 | Dracula palette; THEME-02 is the three activity hexes (`COLOR_PALETTE`), each with the tab weight it paints at (TAB-04), THEME-02a the per-mode ribbon hue and footer label (`MODE_SPECS` `band` / `label`) with both ribbon foregrounds at WCAG AA on every hue (`RIBBON_TEXT` / `RIBBON_HINT`, `test_the_mode_ribbon_meets_wcag_aa`) — the axes never share a table because they never share a surface; `retro` has no ribbon hue; THEME-02b (the watermark slate) retired with the watermarks; THEME-03 is the status panel's colors (`WEB_HUE`, `CODE_HUE`, `BRANCH_HUE` in `hooks/status-panel.tsx`, `test_the_spec_color_table_matches_the_status_panel`); THEME-04 every text color at WCAG AA on the Dracula ground (`STATUSLINE_*_SGR`, `docs/palette.md` contrast table) |
| NFR-01, 03..13 (NFR-02 retired) | 12 | Partial: NFR-06, 12 | Timing reqs advisory; NFR-04 bounds `focus`; NFR-06 soft deps are `tack` / `gh` / `glab` / `osascript`, all `_which`-probed — the `moor` and `anchor` deps went with the branch-review feature in 2.0; NFR-12 closes the loop on NFR-06 — the swallow that keeps a display failure from crashing a hook records to the DIAG-01 log rather than vanishing; NFR-13 gates rich tabs on iTerm2 3.7.10 from the bundle's `CFBundleShortVersionString`, warning in `install` / `config tab.rich` and *bad* in `doctor`, only while `tab.rich` is on (`_iterm_too_old_for_rich`, `ITermVersionGate` in tests/test_rich_tabs.py) |

Numbering gaps (no PROV-04, no CMD-10/CMD-11, no CLI-13, no
STATUS-BAR-04) are intentional. IDs retired in the 1.0 pivot — CMD-12
(`exclusive-configuration`), CLI-04/05 (`bg-image` / `note`), CLI-15
(`clear-screen`), BADGE-08 and BADGE-15 (watermark), NFR-02 (overlay caching),
and the entire OVERLAY namespace — are removed, not missing coverage. The whole
SKILL namespace joins them: beacon ships no skill, so §3.6 holds only the
retirement note. The 2.5.0 mode/activity split retires seven more, each with its
reason recorded in the spec: RES-03 and PROV-03 (the `status` default and its
provider chain — that chain *was* the defect), STATE-03 + STATE-05 (the
pause-time identity freeze and its preservation through auto-resume), STATE-04a
(the natural-language pause matcher), BADGE-10 (the per-mode badge/tab color),
and OVR-05 (the `icon` override).

Two of those ids were later reused rather than left fallow, and both reuses are
live contract: **CLI-15** now numbers `set-name`, the Apple Events title path,
and **BADGE-15** the opt-in badge gate. Two retired *capabilities* also
returned, each under a different id than it left on: `clear-screen` as
STATE-10's `pause --clear-screen`, and `exclusive-configuration` as CLI-18's
quit-write-relaunch orchestration.

## Open items

**⚠ Open 2026-12-11** (found by that day's spec-sync; what was settled the same day is under *Resolved* below).

*Partial — code short of the spec:*

- **Providers not exposed:** RES-02, CMD-01, CMD-15 (`url` / `icon` carry no provider; `show` omits a CMD-33 block). The spec's own CMD-15 example has no `url_provider` either.
- **Silent failures:** DIAG-04 (`_route_doc_for`, `_forge_url`), NFR-12 (panel drops a non-zero `status-panel` exit; `refresh-links` stderr goes to DEVNULL), NFR-06 (`refresh-links` never probes `gh` / `glab`, so an absent CLI logs a `links` error each TTL).
- **Smaller gaps:** OVR-04 (a `/rename` override returns on the next hook, and the cleared `tty` keeps a live session from being parked); HOOK-17 (announcements read from any tool's `stdout`, not Bash only); STATE-13 / WIP-17 (dashboard hard-codes the mode band hexes); CMD-13 / DIAG-05 (a `--dir` wrapper is never checked for drift); PERF-01/02 (Phase A runs `tack tree` for stale sessions); WIP-07 (systemd install never probes the port; no-supervisor exits 1); WIP-10 (card lacks branch, capture time, hash); WIP-19 (expanded folded tile hides its buttons); CLI-22 (a live deferred helper keeps its original settings); THEME-04 (slab text below 4.5:1 on mode bands); STATUS-01 (head runs git, as STATUS-06 allows); STATUS-03 (run definition contradicts *Order*; *Width* tied to the retired `COLUMNS`; issue weight, source numbering stale).

*Drift — code the spec doesn't describe:* the panel and tab-stack tile fold a link that duplicates a head-row part into that part; the panel's red error row; tack `deliverables` from announcements land on the row (STATUS-03 lists anchor's only).

**⚠ Resolved 2026-12-11** (same-day fixes to that spec-sync's findings):

- ~~**Bugs**~~ — fixed with tests: DIAG-05's `log_error(exit=)` crash, DIAG-07's `doctor --json` exit status, DUMP-02's `--compress` to stdout, WIP-18's malformed `focus_origins`, CMD-24's `drop` of a ref the row leads with more of its path, HOOK-09 / BADGE-14 / BADGE-16's caller badge left painted, CMD-06's `reset` leaving the pane managed, HOOK-08a / PERM-01's SessionStart wiping the permission mode it had just recorded (and `/recipe` wiping its own prompt).
- ~~**STATE-16**~~ — spec now parks an `error` session too, as the code did.
- ~~**CLI-18**~~ — settled from iTerm2 3.7.8's source: `MinimalTabStyleOutlineStrength` is read only by the Minimal style, so Compact and Regular drop it (spec now lists three dropped rows); `ColoredUnselectedTabTextProminence` is read by Compact too, and its 3.0 value of `0.3` faded unselected labels to about 2:1, so the layout now retires that value under every style, deleting the key back to iTerm2's `0.5`.
- ~~**PROV-02a**~~ — retired with its code: the ` @ ` location marker had stopped appearing under Claude Code's working-directory handling.
- ~~**CMD-03, CMD-23, STATUS-09, WIP-03, WATCH-02, STATE-02, HOOK-08a**~~ — spec text corrected to what the code does and the newer requirements say.

**⚠ Resolved 2026-09-15** (seven divergences found by that day's spec-sync;
the code was right in every case, so each was settled by correcting the spec):

- ~~**Branch-chip colors**~~ — the profile renders `default` slate `#6272a4`,
  `clean` cyan `#8be9fd`, `diverged` yellow `#f1fa8c`, `untracked` orange
  `#ffb86c`. STATUS-BAR-03 said so; STATUS-BAR-02, THEME-01's prose and
  THEME-03's table still described the pre-hybrid green/orange/gray scheme, and
  THEME-03 called its own hexes authoritative. All three corrected, and the
  default-branch slot added to the table it had never appeared in. A test now
  reads both files and compares them (`test_the_spec_chip_table_matches_the_profile_it_documents`)
  — the table's claim of authority is what had been resting on nothing.
- ~~**BADGE-13's transparency half**~~ — dropped. The badge color arrives by the
  same OSC that carries every state color (CLI-10) and that control has no alpha;
  delivering transparency would mean writing the color through the profile as
  well, splitting one value across two writers.
- ~~**STATE-10's iTerm2 gate**~~ — removed from the requirement. The escape
  sequence is the standard one every terminal answers, so conditioning the clear
  on which terminal is attached would have required sniffing this path has no
  other reason to do.
- ~~**DIAG-04's scope**~~ — widened to cover failures of beacon's own writes that
  it swallows under NFR-06, not only shell-outs. The case that prompted it: a
  sweep that cannot write its stamp file stops pruning silently, which is the
  failure the log exists to surface.
- ~~**WATCH-01's `q`**~~ — the requirement promised `q` unconditionally while the
  fallback path offers only an interrupt. Restated as the affordance rather than
  the mechanism: an interrupt quits on every platform, and `q` also quits where
  the terminal can hand over a single keypress. The earlier draft of this fix
  named the POSIX terminal API, which would have written the mechanism into the
  contract — the same defect the quality audit flagged in fifteen other
  requirements.
- ~~**TITLE-04's polling**~~ — the requirement had the shell's backgrounded job
  poll for the engagement marker; it checks once. The requirement now says so and
  carries the reason the shell gives for not waiting: a deferred write lands last
  and strands an engaged pane on the interactive title, and every ordinary tab
  would pay the wait for a marker it never receives.
- ~~**PROV-08's icon ordering**~~ — `ICON_CANDIDATES` orders by location before
  format, so `docs/favicon.png` outranks a root `favicon.svg`. Requirement
  reworded to "SVG preferred over raster **within each location**". Decided in
  favor of the code: at dashboard-favicon size the format barely shows, and where
  a project puts its icon is the better statement of which icon it means.

**⚠ Resolved 2026-08-24** (both found by that day's spec-sync, both fixed rather
than carried):

- ~~**`resolve-url` orphan**~~ — the subcommand had no requirement and no
  caller: the shell dropped it from the per-prompt path (a test asserts it stays
  gone), no hook, status-bar action, or dashboard reached it, and it was hidden
  from completions. `cmd_resolve_url` and its three registrations are deleted;
  the `resolve_url()` function they wrapped keeps its live callers. `copy-url`
  is untouched — CMD-14 covers it and it is user-facing.
- ~~**PERF-01..04 in the retired bullet form**~~ — normalized to the `XX-NN.`
  heading form every other category uses, so a single-pattern inventory pass
  reads all 169 instead of silently undercounting by four.

### From the 2026-07-06 spec-sync

All divergences from the 2026-07-06 spec-sync are now **closed** — captured to
spec, resolved by hand, or explicitly declined. Kept here as the decision record.

**⚠ Resolved 2026-07-06:**

- ~~**CMD-16 duplicated**~~ — `data-dir` renumbered to `CMD-21`; `review` keeps
  CMD-16.
- ~~**`pending-attention` type orphan**~~ — deleted the unused
  `pending_attention_type` capture (Notification handler now writes a constant
  marker; the `resolve()` and wip-record pass-throughs removed) and the stale
  `BADGE-15` comment. The marker's presence still drives `blocked` (unchanged);
  only the never-read prompt-type value is gone. Tests green (195).

**→ to-spec — captured 2026-07-06** (four of the five drift items canonized):
WIP-15 (same-project z-stack), WIP-16 (automatic route-group grouping), RENDER-06
(suppress native iTerm2 notifications), HOOK-10 (emit ambient rules at
SessionStart) are now in the spec and Covered.

**Declined (left as intentional non-contract):**

- **Waiting-pill focus** — clicking the WAITING pill focuses the session (a 2nd
  affordance beside the `go` control). Reviewed in the `--to-spec` pass and *not*
  canonized: it over-specifies the reference dashboard, which WIP-10 explicitly
  frames as restyleable. The behavior stays in the code; if a future consumer
  contract needs it, revisit.

Note: the dashboard **needs-you band** (waiting sessions hoisted into a pinned
top band, removed from the sessions below) is *already* WIP-10 ("a prominent band
above the calmer sessions") — recent code realigned to it, not drift.

**Requirement quality:**

- ~~Text-drift: `BADGE-04` / `BADGE-05`~~ — **fixed 2026-07-06**: both now
  attribute the badge project + PROV-05 root walk to the plugin (`_publish_anchor`),
  with a note that the shell mirrors the walk for its own chips but never writes
  `beacon_project` (BADGE-02).
- Advisory, intentionally left as-is (they fight the spec's deliberate
  prose-plus-mechanism style): `HOOK-03c` (literal `^\s*ready\b`, already hedged
  "currently"), `CMD-16 review` (moor sidecar documented as the contract),
  `BADGE-09a` (clear as prose), `PROV-02a` (split into a/b/c/d — churn, little
  contract gain). Revisit if the spec ever moves to strict EARS.

## Audit history

### 2026-12-29 — A session carries links of its own

+2 IDs (CMD-34, STATUS-11, both Covered), 223 → 225: `beacon link` and the links it puts on the status panel. HOOK-08a, STATUS-06, and the tab stack's tile amended to match. Rows updated by hand alongside the change; not a full re-audit.

### 2026-12-30 — `/clear` moves beside the note

STATUS-10 amended, still Covered: the button follows the mode's note rather than docking at the panel's bottom right, and is labeled `/clear`. No ID added.

### 2026-12-22 — A finished session offers `clear`

+1 ID (STATUS-10, Covered), 222 → 223: the status panel's `clear` button, drawn only in `done`. HOOK-13a amended: a published release moves the session to `done` rather than `dev`. Rows updated by hand alongside the change; not a full re-audit.

### 2026-12-11 — spec-sync (full re-audit) and fixes

STATUS.md updated: +11 IDs, −1 retired (208 → 218); 197 Covered, 21 Partial, 0 Contradicts. The 11 IDs the table lacked (BADGE-16, CLI-21, CLI-22, CMD-08a, CMD-32, STATE-16, STATE-17, STATUS-01a, TITLE-05b, TITLE-06a, WIP-21) were added; the first full forward pass since 2026-09-15 found 31 Partial and 6 Contradicts, of which ten bugs were fixed, PROV-02a retired, and all six contradictions settled the same day. STATUS-08 gained the group page for a directory of clones.

### 2026-11-25 — One data dir for every caller

§6.2 rewritten: state lives in one directory every caller computes from the environment (`_data_dir`), not Claude Code's per-install `CLAUDE_PLUGIN_DATA`, which split a machine's sessions between `beacon-inline` and `beacon-<marketplace>`. 2.x state is adopted once (`_adopt_legacy_state`, re-run by `serve` each minute for sessions still on 2.x hooks); DIAG-01's doctor names a 2.x install still writing its old dir (`DataDirResolution`). No requirement ids added.

### 2026-11-25 — Pop-out tiles draw the status panel

+2 IDs, 195 → 197. WIP-22 (`GET /panel/<hash>`) and WIP-23 (`POST /open`) added, both Covered; WIP-19 amended so each pop-out tile is that session's status panel, and WIP-18's route list carries both new routes. A scoped pass, not a full re-audit.

### 2026-11-24 — Modes move into the status panel (3.0)

+2 IDs, −2 retired; the count holds at 195. STATUS-09 (the mode ribbon and footer label) and RENDER-07 (the engagement swap into `beacon`, split out of RENDER-05's re-emit rule) added; RENDER-05 (per-mode profiles, backgrounds, watermarks) and THEME-02b (the watermark slate) retired. THEME-02a rewritten as the ribbon hue table, WIP-17 now echoes the ribbon rather than the pane, HOOK-09 and BADGE-14 no longer swap the profile on the way out, and the base profile is renamed `beacon-dev` → `beacon`. Rows updated by hand alongside the change; not a full re-audit.

### 2026-11-15 — Coverage refresh (spec-status), HOOK-18 only

+1 ID (HOOK-18, Covered). Auditing the subscriber against the bridge.ai suite contract found no off switch and C1 control characters passing the display filter; both fixed. A scoped pass, not a full re-audit.

### 2026-10-06 — Coverage refresh (spec-status), PROV-10 only

STATUS.md updated: +1 ID (PROV-10, Covered). The forward pass covered PROV-02 and PROV-10 only; the header count and the other rows still date from the 2026-09-15 audit.

### 2026-09-15 — spec-sync --to-spec

+7 IDs, 188 → 195, and 7 divergences recorded above rather than resolved.

Ledger first: HOOK-14 now delivers the freshness finding on `systemMessage` as
well as `additionalContext`, and DIAG-05 gained the `entry points` row that runs
the same check on demand. CLI-20 (`reset-layout`) and WIP-18a (refusals recorded
to the error log) shipped in 2.13.0 and were never ledgered; both were read
against the code and recorded Covered.

Then a full-domain sync captured four behaviors the code had and the spec did
not — WIP-18b (CORS preflight), WIP-19 (the pop-out panel), WIP-20 (the expanded
turn rendered as Markdown, escaped, with link schemes restricted) and CMD-31
(the `task` / `project` shorthand) — and amended CLI-02, PROV-08, DIAG-07 and
CMD-30 to describe what their code already does. Six requirements were restated
in EARS form without changing what they require: THEME-02, THEME-02a, STATE-13,
DUMP-04, WIP-02, WIP-10.

Seven divergences between the spec and the code were then settled, all seven by
correcting the spec — the branch-chip colors across three sites, BADGE-13's
transparency clause, STATE-10's iTerm2 gate, DIAG-04's scope, WATCH-01's quit
key, TITLE-04's polling, and PROV-08's icon ordering. They are recorded under
Open items.

Every requirement also became its own `#### ID` heading, so `SPEC.md#res-01`
addresses one requirement instead of a 1400-line file. The numbered category
headings stayed as they were: AGENTS.md cross-references §4.1, §4.8 and §6.10,
and renaming the categories would break those for an anchor nobody links to.

### 2026-09-10 — Coverage refresh (spec-status)

+1 ID, 187 → 188. CLI-19 (`remigrate-profiles`) re-arms the one-shot migration
iTerm2 3.7.0 repairs a stopped-loading profile with. DIAG-05 detects that state
and CMD-23's `--remigrate` clears it, so the detection and the remedy ship
together. CLI-18 amended in place: it is one of two preference writers rather
than the only one.

### 2026-09-03 — Coverage refresh (spec-status), third pass

−2 IDs, 189 → 187. BADGE-09b and TITLE-07 retired one release after landing:
colour is the only pre-attentive channel, so the permission axis takes no
terminal surface (PERM-02 rewritten) and the `?` that bought back what the
colour displaced has nothing left to do. TITLE-06 absorbed the dev lead — a
space, not a mark. §4.8 and TITLE-05 corrected: the Minimal style CLI-18 pins
does not draw the OS window title in the frame and it reaches neither Mission
Control nor ⌘-Tab, so line 1 is shaped for the tab strip.

### 2026-09-03 — Coverage refresh (spec-status), second pass

+1 ID, 188 → 189: TAB-04 weights each color state's hue per state for the tab
alone, since CLI-18 now pins iTerm2's Minimal style and Minimal fills the whole
tab with the color. TAB-01 and THEME-02 amended in place, and CLI-18's audited
set grew to eight with `TabStyleWithAutomaticOption`.

### 2026-09-03 — Coverage refresh (spec-status)

+4 IDs, 184 → 188, all Covered: PERM-01..02 open a new §3.3a for the hook-observed
permission axis, BADGE-09b gives a planning session the tab color ahead of the
activity color and its sticky marker, and TITLE-07 takes the displaced
attention signal onto the tab glyph as `?`. The context paragraph's axis count
went with them (two → three), and the TAB-01, THEME-02 and WIP-12 notes were
amended in place where they named the activity color as the whole of the color channel.

### 2026-09-02 — Coverage refresh (spec-status)

No ID change; 184 IDs, all Covered. WIP-02, WIP-09 and PROV-07's tack tier
amended in place: the route a session is working now comes from tack's
`session.started` / `session.ended` announcements rather than a scan of
`$TACK_HOME/routes/*.yaml` for the session id, and the four location heuristics
below that scan (`.tack` pin, branch, project name whole and by basename) are
gone. What the route currently holds is read from `tack tree <slug> --json`,
which is grammar tack publishes, where the route files were a schema it can
change silently. `announced.route` joins the state listing.

### 2026-09-02 — Coverage refresh (spec-status)

+1 ID (HOOK-08c, Covered): a PostToolUse whose Bash command names a
branch-moving git subcommand republishes the branch slots on the spot, where
HOOK-08b's per-turn publish had left a mid-turn push painting `↑1` for the rest
of the turn. 183 → 184 IDs, all Covered. STATUS-02, STATUS-03, PROV-07,
and HOOK-08a amended in place for the same event work: three of anchor's new
announcements (`cr.merged`, `issue.created`, `release.created`) now feed the row
directly, an announced CR publishes the link on arrival rather than at Stop, and
the fresh-start wipe covers the `announced.*` fields it was scoped to all along.

### 2026-09-01 — Coverage refresh (spec-status)

+1 ID (HOOK-03e, Covered): `PermissionRequest` joins the `Notification` hook as
a writer of `activity = waiting` + `pending-attention`, closing the six-second
window in which a blocked session still painted its tab busy. 182 → 183 IDs,
all Covered. HOOK-03 and HOOK-03d amended in place: the Notification hook is
unmatched and reads `notification_type` from the payload, so the attention
kinds are an allowlist in the handler rather than a matcher per kind in the
wiring.

### 2026-08-31 — Coverage refresh (spec-status)

+1 ID (WIP-18, Covered): the loopback + origin access model now governs every
`serve` route, not only the mutating two. 181 → 182 IDs, all Covered. FOCUS-02
(handle shape re-checked at every read), FOCUS-04 / FORGET-03 (restated on top
of WIP-18), WIP-06 (the age sweep runs unprompted at SessionStart), CLI-18 (the
helper log is created exclusively) and §6.2 (0700 dirs / 0600 files) amended in
place; all still Covered, no other count change.

### 2026-08-30 — Coverage refresh (spec-status)

+1 ID (HOOK-13, Covered): the release skill's invocation now enters `release` mode, read from both
shapes an invocation arrives in. 180 → 181 IDs, all Covered.

### 2026-08-30 — Coverage refresh (spec-status)

+1 ID (HOOK-12, Covered): a `claude` started inside a live pane now takes its
own state bucket instead of the host's. 179 → 180 IDs, all Covered. WIP-01
amended in place — the row reads a `project` override above the anchor, as the
render chain does; still Covered, no count change.

### 2026-08-27 — Coverage refresh (spec-status)

168 IDs, all Covered, 0 needs-decision — coverage unchanged. CLI-15 corrected
from retired to live: the id was reused for `set-name` when the spec moved to
the root SPEC.md, and the CLI row's count had counted it all along while its
label and the numbering-gaps note still retired it as `clear-screen`.

### 2026-08-26 — Coverage refresh (spec-status)

168 IDs, all Covered, 0 needs-decision. Net +5, of which only +3 are new:
STATE-15, TITLE-05a, and HOOK-03d land the stood-down split — a mode declares
whether it means the session is at a halt, and two behaviors read it. The other
+2 corrects this header, which read 163 against a category table summing to 165;
the table was right.

### 2026-08-24 — Coverage refresh (spec-status)

163 IDs, all Covered, 0 needs-decision. Net −2: STATE-14 and HOOK-11 retired
with the `handoff` mode — the mode set is now `dev`, `pause`, `release`,
`retro`, `done`. `AUTO_RESUME_MODES` drops to one member (STATE-04) and
`_skill_invocation` / `SLASH_COMMAND_RE` go with HOOK-11, their only caller.

### 2026-08-24 — Full spec-sync + coverage refresh (spec-sync, spec-status)

Coverage unchanged at 169/169 Covered. CLI-18 (audit table, `HideTab`,
`StatusBarPosition` → top), STATUS-BAR-01 (colour inheritance, pane-scoped
`AWDS Pane Option`), STATUS-BAR-09 (button width cap) and RENDER-05 (three
colour keys per mode background) gained evidence. Both divergences the sync
found were fixed in the same pass: the `resolve-url` orphan deleted, and
PERF-01..04 normalized onto the current ID-heading form.

### 2026-08-21 — Coverage refresh (spec-status)

165 IDs, all Covered, 0 needs-decision. Net −4 for the mode/activity split
(#38): RES-06/-07 and THEME-02a added; RES-03, PROV-03, OVR-05, STATE-03,
STATE-04a, STATE-05 and BADGE-10 retired. RES-04/-05 keep their original
numbers — an earlier draft renumbered them down into RES-03's slot, which would
have silently changed what two published IDs mean; the pre-existing RES-05
cross-references at BADGE-03 and §6.6 (which meant the task rule, RES-04) are
corrected in the same pass.

### 2026-08-20 — Coverage refresh (spec-status)

167 IDs, all Covered, 0 needs-decision. Net −2: SKILL-01/02/03 and CMD-18
retired, CMD-25 (`/beacon:pause`) and CMD-26 (`/beacon:install-beacon`) added. CMD-13
rewritten in place — `install-cli` folds into CMD-08, which gains `--dir` — and
CMD-17 loses the `/beacon:beacon` bare-invocation clause with the command. Two
slash commands remain, both user-invocable only, so no model-facing beacon
surface is a command.
### 2026-08-18 — Coverage refresh (spec-status)

STATUS.md updated: coverage unchanged at 171 Covered; HOOK-11 amended in place
to cover the typed `/tack:end` slash command alongside the `Skill` tool call,
and STATE-04 to name the two prompts that set a mode rather than leaving one.

### 2026-08-17 — Add the `handoff` mode state (spec-status)

+2 IDs (STATE-14, HOOK-11), both Covered. Adds `handoff` alongside `paused` /
`release` / `retro` / `done`: a mode state for a session mid-transition to
another tool/skill/session, entered by hand (`beacon handoff`, STATE-14) or
automatically when `PostToolUse` observes a `Skill` call naming tack's
`tack:end` session-close skill (HOOK-11). It borrows only `paused`'s
auto-resume trait (STATE-04, generalized to `AUTO_RESUME_STATUSES`) — no
identity-freeze snapshot, no watermark image, no other trace of `paused`'s
semantics. Every mode-name enumeration this touches (STATE-01/04/08/09/11/13,
HOOK-03a/09, CMD-04/18, WIP-03/17, BADGE-09a/11, RENDER-04/05, THEME-02,
STATUS-BAR-01, and the §4/§6 surface lists) was amended in place rather than
minted as new IDs, matching how `done` was added.

### 2026-08-05 — Coverage refresh (spec-status)

169 IDs unchanged, all Covered, 0 needs-decision. No new IDs. Records the
STATUSLINE row note the status-line wiring commit amended in place: `install`
writes the `statusLine` key into `~/.claude/settings.json` (`_install_statusline`),
and STATUS-03's session scope now takes a route's open work — `pending` as
well as `in_progress` (`_OPEN_TACK_STATUSES`, `_tack_in_session_scope`).

### 2026-08-03 — Status-line link held to the session window (spec-status)

No new IDs. **STATUS-02** amended in place: the fallback link renders the
resolved URL whenever the deliverables list is empty, which is every fresh
session, so the pre-session delivery STATUS-03 had just stopped recording
came back through that path. The persisted link now substitutes PROV-07's
location tiers in that case (`_location_url_at`); click-time `↖ web` keeps the
unsubstituted answer. STATUS-03's own note is unchanged, and its
"serviceable click target" rationale now names only `↖ web`.

### 2026-08-03 — Coverage refresh (spec-status)

STATUS.md updated: 169 IDs unchanged, all Covered, 0 needs-decision. No new IDs;
seven requirements were amended in place and their row notes re-sourced —
HOOK-08a (stamps `session_started_at`), HOOK-09 / TITLE-04 (the disengage name
handback and its ordering ahead of the var blanking), TITLE-02 (§6.10 caveat 7,
the session name as a profile-`Name` override), WIP-06 (`prune` sweeps the
per-pane cache), STATUS-03 (row acquisition scoped to one Claude session),
and STATUS-BAR-07 (default `cmd` now a bare `code`).

### 2026-08-02 — Coverage refresh (spec-status)

STATUS.md updated: 164 → 169 IDs, all Covered, 0 needs-decision. +1 new
(CMD-24, `drop`); +4 that existed in the spec but had never been balanced into
the table (BADGE-15, CLI-18, TITLE-05, TITLE-06). Retired the 2026-07-30
hand-reconciliation caveat: the three untallied rows it flagged are now
reconciled, and the `PERF-01..04` row was never sourceless — PERF declares its
ids as `**[PERF-NN]**` where every other domain uses `**XX-NN.**`, so a count
reading only the second form missed the block. Corrected the numbering-gaps note,
which listed BADGE-15 as retired while the id was live. STATUS-03's note now
records the tack-route acquisition path (issue #31).

### 2026-07-08 — `review` delegates to anchor on the default branch (issue #13)

No new IDs. Amended **CMD-16** and **NFR-06** in place: on the default branch
with a dirty working tree, `beacon review` now delegates to anchor's
`review-diff.sh --local` (working-tree vs `HEAD`) instead of reporting "nothing
to review", relaying its `REVIEW_VERDICT` / `REVIEW_OUTPUT` verbatim. anchor is a
soft dependency (NFR-06) probed via Claude Code's plugin registry
(`~/.claude/plugins/installed_plugins.json`, `_anchor_review_script`) rather than
`_which`, since it ships as a plugin, not a `$PATH` binary; absent anchor or a
clean tree stays inert, with no beacon-native copy of the diff. Feature-branch
behavior (`<default>...HEAD`) is untouched. Count unchanged (158).

### 2026-07-08 — TITLE + DUMP domains, /rename fold (hand reconciliation, 1.21.0)

Ledger had drifted two releases behind (still read 1.19.0). Reconciled by hand
because `/sextant:spec-status` is model-invocation-disabled. Added the **TITLE**
row (TITLE-01..04, §4.8 window title — landed 1.20.0, never balanced into the
table) and the **DUMP** row (DUMP-01..04, export/import — 1.21.0). PROV-02 now
folds a `/rename` into the task override (recency-wins) and PROV-02a's wander
marker became a ` @ ` separator; the PROV row notes were updated in 1.21.0.
Fixed a dangling `DUMP-05` reference in `scripts/beacon` (the spec defines only
DUMP-01..04). Still owed: a full `spec-status` pass to reconcile the per-domain
row counts to 158 (the `PERF-01..04` row has no matching spec IDs; the `CLI` row
undercounts by one) — flagged in the header.

### 2026-07-07 — SDLC cycle profiles (new-feature, hand audit for 1.19.0)

Statuses reorganized into named SDLC cycles (STATE-13). The dev cycle
(`idle`/`working`/`waiting`) keeps its activity colors but green is retired
from it — at rest is now a neutral gray — so green can pin the new `release`
mode (STATE-11, `beacon-release`, a launch-sky navy pane + rocket watermark).
`wrapping` → `retro` and `releasing` → `release`; the base profile `beacon` →
`beacon-dev` and the mode profiles → `beacon-pause` / `beacon-release` /
`beacon-retro` / `beacon-done` (install sweeps the old names). `done` now
suppresses the task, keeping the project (STATE-12). The `||` badge/fleet glyph
is gone — BADGE-11 rewritten so every cycle reads by background + color alone.
New IDs: STATE-11, STATE-12, STATE-13, CMD-22 (`/beacon:release`); the two
append collisions caught in review (STATE-10 vs `pause --clear-screen`, CMD-21
vs `data-dir`) were renumbered so the shipped IDs kept their meaning. Colors
stay Dracula-sourced (THEME-01). Docs: new **The beacon palette** page +
refreshed fleet screenshots. Coverage 149 → 153, all Covered.

### 2026-07-06 — Delete pending-attention orphan + fix BADGE-04/05 drift (hand fix)

Removed the never-read `pending_attention_type` capture: the Notification handler
now writes a constant `pending-attention` marker (presence still forces `blocked`
via `_logical_state_for`, unchanged), and the `resolve()` + wip-record
pass-throughs and the stale `BADGE-15` comment are gone. Reworded BADGE-04/05 to
attribute the badge project + PROV-05 root walk to the plugin (`_publish_anchor`),
since the shell no longer writes `beacon_project` (BADGE-02). No ID count change
(148). All 195 unit tests green.

### 2026-07-06 — Resolve CMD-16 duplicate (hand fix)

Renumbered the duplicated `data-dir` requirement from CMD-16 to **CMD-21**
(relocated to the end of the CMD block); `review` keeps CMD-16. All other CMD-16
references (§4.1 review button, `scripts/beacon`, `tests/`) point to `review` and
are unaffected. 147 → 148 distinct IDs (the doubled ID is now two).

### 2026-07-06 — Capture dashboard/hook drift (spec-sync --to-spec)

+4 IDs. Canonized four spec-silent drift items surfaced by the same-day refresh:
WIP-15 (same-project z-stack collapse), WIP-16 (automatic route-group grouping,
groupless headerless at bottom, no toggle), RENDER-06 (beacon profile disables
iTerm2's native notifications), HOOK-10 (SessionStart emits the bundled ambient
rules). A fifth item — the waiting-pill focus affordance — was reviewed and
declined as over-specifying the restyleable reference dashboard. 143 → 147
Covered. CMD-16 duplicate and the `pending_attention_type` orphan remain open
(defect / needs-decision, not drift to canonize).

### 2026-07-06 — Full spec-sync refresh to v1.17.0 (spec-sync)

Ledger was stale at v1.9.0 (137). Full-domain sweep of all 143 requirement IDs
against the code: still 0 Missing, 0 Contradicts. +6 IDs Covered since the last
audit — PROV-09, STATE-09 (`done`), STATE-10 (`pause --clear-screen`), CMD-20
(`/beacon:done`), WIP-13 (`agent_color`), WIP-14 (`latest_turn_full` +
`/turn/<hash>`). 137 → 143 Covered. Surfaced one spec defect (CMD-16 duplicated),
one orphan (`pending_attention_type`), five spec-silent dashboard/hook drift
items, and requirement-quality flags — all recorded under **Open items**; none
written to the spec (default mode proposes, doesn't canonize).

### 2026-06-22 — Mode profiles: paused background + `||` glyph + wrapping (new-feature)

+5 IDs. Background-on-pause family: RENDER-05 (a **mode state** owns a dedicated
dynamic profile — `MODE_SPECS` — for a background a color OSC can't set; the
swap re-emits the badge format, user vars, and badge/tab color it wipes), BADGE-11
(the `||` pause glyph prefixes the badge text while paused), WIP-12 (the same glyph
prefixes the paused reason across the human table, `watch`, and the dashboard).
New `wrapping` mode (post-work follow-up / retro): STATE-08 (`wrap` synonym, persists,
no freeze, no auto-resume) and CMD-19 (`/beacon:wrap` shim). `paused` gains a muted
purple background `#3c3357` + a faint `||` background image (`iterm/paused-bg.png`);
`wrapping` is a muted green `#2c4636` with a teal-green badge `#34c79d`. §4.1's
do-not-paint list now scopes the background (color + image) as a mode-only exception.
132 → 137 Covered.

### 2026-06-20 — Coverage refresh (spec-status)

+1 ID for the 1.9.0 release: WIP-11 (auto-derived `latest_turn` in the wip
payload — the session's most recent human/agent turn, written at hook time and
ellipsized to card width by the dashboard). 131 → 132 Covered.

### 2026-06-17 — Coverage refresh (spec-status)

+1 ID for the 1.8.0 release: WIP-10 (bundled reference dashboard served at `/`,
`dashboard/index.html`, with the cross-platform fleet-view work). 130 → 131
Covered.

### 2026-06-17 — Coverage refresh (spec-status)

+6 IDs for the 1.7.0 release: WIP-09 (session→tack bound `tacks` in the wip
payload), CMD-18 (`/beacon:pause` shim), PERF-01..04 (fleet-scan performance
objectives + `wip --timing`). STATE-03 reworded — the paused snapshot now reads
the cached `resolved` state instead of re-resolving (network-free, preserves
overrides); still Covered, no count change. 124 → 130 Covered.

### 2026-06-09 — Coverage refresh (spec-status)

WIP-03 extended: paused sessions are exempt from the activity window (`collect_sessions` in `scripts/beacon`, `test_since_exempts_paused_sessions`). Still Covered, no count change.

### 2026-06-08 — Project icons (new-feature)

Added the `icon` provider chain (PROV-08), the `icon` field + `/icon/<hash>`
serve route (WIP-01 extended, WIP-08 new), and the dedicated `icon` override
(OVR-05). The fleet view now carries each project's favicon so a dashboard can
tell work streams apart. 118 → 121 Covered.

### 2026-06-07 — Coverage refresh (spec-status)

1.0 pivot landed in the code: FOCUS-01..04 + CLI-17 (dashboard focus) now
Covered; CMD-08 / RENDER-04 (was Contradicts) and STATUS-BAR-01 / TAB-01 (was
Partial) now Covered — color is OSC `badge-color`/`tab-color` over the single
base profile and the `focus` chain ships. NFR row count corrected 11 → 10
(NFR-02 retired, not coverage). 110 → 118 Covered; 0 Partial, 0
Missing/Contradicts. Open / Needs Decision section removed (no open items).

### 2026-06-07 — Coverage refresh (spec-status)

PROV-02a behavior revised (the @<project> marker now applies only while working and clears at rest); still Covered, no count change. Added HOOK-09 (SessionEnd disengages the pane), Covered; 109 → 110 Covered.

### 2026-06-06 — Coverage refresh (spec-status)

PROV-02a behavior revised (wander now prefixes an @<project> marker plus task); still Covered, no count change.

### 2026-06-05 — Coverage refresh (spec-status)

STATUS.md updated: +1 ID (PROV-02a, Covered), 108 → 109 Covered.

## How to use this file

When you implement a new requirement, change the row's status and add an
evidence pointer. When an audit reveals drift, update the row to **Partial**
or **Contradicts** with a one-line note.
