# beacon: Specification

At-a-glance session awareness across concurrent Claude Code sessions. Each session displays its identity (which project, what task), the phase it has declared itself in (`mode`, with an optional note), and what is happening right now (`activity`) on surfaces the user can scan without focusing.

beacon surfaces that state two ways:

- a **terminal-agnostic sessions view** (§3.8): `wip` / `watch` / `serve` read every session's state and render it as a snapshot, a live TTY view, or a localhost HTTP feed for an external dashboard. A session row in that dashboard can be clicked to focus its window (§3.9). The sessions view paints no per-pane surface, so it works in any terminal with Python 3.
- an **iTerm2 per-pane render adapter** (§4): it paints a single session's state onto its own pane (tab label and color, and an opt-in badge) so the user can scan many panes without focusing each.

A plain zsh is a session of its own (§6.5): the shell integration draws its mode and note, project, and task at every prompt, as the window title and a segment ending its prompt, in any terminal.

Inside each Claude Code session, the **status panel** (§4.9) draws that session's own project, branch, task, and work in the band above the prompt, along with its declared mode (STATUS-09), in any terminal. Through 2.x the same context went to Claude Code's `statusLine` row and an iTerm2 status bar; 3.0 retired both for the panel. "The row" in §4.9 is the status panel's lines, which the `statusLine` row carried first.

This document specifies requirements in [EARS](https://alistairmavin.com/ears/) form. §3 is render-agnostic and applies to any adapter; §4 collects the iTerm2-specific implementation (macOS, zsh).

---

## 1. Concepts

### 1.1 Session

A single Claude Code instance running in a terminal window or pane. Sessions are independent and may number in the dozens concurrently. Session identity must persist across the lifetime of the terminal session (not just one Claude turn).

### 1.2 Signals

These fields together describe a session. They are orthogonal (each varies independently of the others), and they differ in **who writes them**, which is what a consumer needs to know to read one correctly.

| Field | Cardinality | Written by | Answers |
|---|---|---|---|
| `project` | 1 | Resolved (PROV-01), overridable | *Which codebase* is this session in |
| `task` | 0..1 | Resolved (PROV-02), overridable | *What unit of work* is it on |
| `mode` | 1, default `dev` (+ a note) | **Declared** by a user or skill | *What phase* has it declared itself in |
| `activity` | 1, default `idle` | **Observed** by hooks | *What is happening right now* |
| `permission` | 1, default not planning | **Observed** by hooks | *What the session is allowed to do* |

Read that column before reading a value. `mode` is a claim the session makes about itself and persists until it is left; `activity` and `permission` are facts the hooks report, the first rewritten several times a turn and the second whenever the user changes it; `task` is a durable headline that may be an override, a PR title, or merely the branch name (which is why every resolved signal reports its provider, RES-02).

`mode` and `activity` were one `status` field until 2.5.0, merged by a provider chain that ranked the declared value above the observed one. The declared value therefore *discarded* the observed one, so a session in `release`, `retro`, or `done` could not report that it was blocked on the user, suppressing the one signal meant to interrupt. They are now separate fields with no chain between them (RES-06).

`branch` appears alongside these in the export surfaces but is **not** a signal: it comes straight from git, and an empty value means "on the repo's default branch", not "unknown" and not "detached".

A mode's **note** is not a fifth field. It is an argument of the mode, stored with it and cleared with it (STATE-02): only entering a mode writes either, and leaving one drops both. Recall context for the sessions view is `latest_turn`'s job (WIP-11), which is derived from the transcript and needs no cooperation.

### 1.3 Mode, activity, and permission values

**`activity` = what's happening right now.** Hook-driven, and the only writer. Default `idle`.

| Value | Meaning | Written by |
|:---|:---|:---|
| `idle` | Not actively engaged (turn just ended, just opened, freshly resumed) | Default; Hook Stop (turn finished, calm); the idle sweep's park (STATE-16) |
| `working` | Claude is processing a turn | Hook UserPromptSubmit; Hook PreToolUse / PostToolUse (any tool) |
| `blocked` | Something is blocked on the user (a permission ask, a question, an MCP elicitation, an unanswered prompt; highest user-attention priority) | Hook PermissionRequest (HOOK-03e); Hook Notification, attention kinds (HOOK-03) |
| `error` | The turn ended on an API error (a rate limit, an overloaded or failed server, an auth or billing failure) and won't resume until the user acts | Hook StopFailure (HOOK-16) |
| `background` | The turn ended with background work still running (a shell, a subagent, a monitor, a workflow), which wakes the session when it finishes | Hook Stop, while its payload lists running tasks (HOOK-02a) |

The values take OSC 7501's `state` names, so beacon and a terminal drawing Claude Code's program status (RENDER-06b) describe a session in one vocabulary. `idle` covers both 7501's `idle` and its `done`: the two differ by whether the user has looked at the pane since the turn finished, which only the terminal can observe, so a finished turn reads `idle` until the next prompt. beacon's own `done` is a mode (below): a whole session declared finished, where 7501's `done` is one turn observed finished. A block also records what it waits on, in 7501's `kind` names (HOOK-03g). A review a tool holds open outside Claude Code is a third kind, `review`, held by its caller rather than observed by a hook (CMD-33). `background` has no 7501 counterpart: since Claude Code 2.1.326 a terminal drawing 7501 lists the background commands, monitors and MCP tasks such a session waits on and shows it as `working`, while beacon paints it in the `idle` color with the `⏳` lead (TITLE-06), because it needs nothing from the user.

Activity has no declared tier: it cannot be set by hand. A pinned activity outranks the hooks and goes stale the moment the session moves on, which is what it did in practice: every pinned activity found in live state was contradicting the hooks beneath it, painting tabs `working` for months while the sessions were in fact blocked on the user.

**`mode` = what phase the session has declared itself in.** Set by a user or a skill; persists until left. Absent = `dev`, the default cycle.

| Value | Meaning | Declared by | Leaves on |
|:---|:---|:---|:---|
| `dev` | Everyday development, no declaration | (the absence of a mode) | — |
| `pause` | The session is parked | `/beacon:pause` (CMD-25), `beacon pause`, `beacon status pause`; the idle sweep (STATE-16) | the next prompt (STATE-04) |
| `release` | A release / ship-it flow is in progress | `beacon release` or `beacon status release`; the release skill's invocation (HOOK-13) | the release's announcement, into `done` (HOOK-13a) / `resume` / `status dev` / session end |
| `retro` | A post-work follow-up / retro phase | `beacon retro` or `beacon status retro` | `resume` / `status dev` / session end |
| `done` | Session is complete and ready to hand off | `beacon done` or `beacon status done`; a published release (HOOK-13a) | `resume` / `status dev` / session end |

Every mode owns a glyph for its tab (TITLE-06) and a label for Claude Code's footer, and every mode but `retro` a hue for the status panel's ribbon (STATUS-09). `pause` is a user halt; `release` marks a ship-it flow (the one *active* mode); `retro` is a deliberate closing-out phase; `done` is the terminal "this session is finished" signal a closing-out skill reaches for instead of `pause`.

Each mode accepts an optional note: `beacon pause "waiting for the VPN"`. The note surfaces in the status panel (its ribbon, STATUS-09, or line 1 for a mode with none, STATUS-01) and the sessions view (§3.8); it is never painted on the pane, where there is no room for prose.

**`permission` = what the session is allowed to do.** Hook-observed like `activity`, and settable by nothing: it is the user's own Claude Code keystroke. Beacon reads one distinction out of it, whether the session is in **plan mode** (PERM-01), because that is the only value that changes what the session *is* rather than how often it asks. It surfaces in the sessions view and paints no terminal surface (PERM-02): the tab's two channels are spent on urgency and the declared mode, and color in particular is the only pre-attentive one.

| Value | Meaning | Written by |
|:---|:---|:---|
| not planning | The session can act: `default`, `acceptEdits`, or `auto` (the distinction between them is beacon's to ignore) | Default; any hook whose payload reports one of those |
| planning | Plan mode: the session may read and propose, not change | Any hook whose payload reports `permission_mode: plan` |

### 1.4 Render target

A surface where signal state becomes visible. Two ship today: the render-agnostic sessions view (§3.8), which reads across all sessions and works in any terminal, and the iTerm2 per-pane adapter (§4), which paints one session's state onto its own pane. Render targets are pluggable; other plausible per-pane adapters: tmux status line, menubar app, Stream Deck, kitty.

### 1.5 Render collaborators

Three components paint:

- **CLI** (`beacon-iterm`): a stateless executable that translates simple commands into iTerm2 control operations: escape sequences written to `/dev/tty` for the painted surfaces, and Apple Events for out-of-band actions like focusing a session. Knows nothing about signals, sessions, or projects. The only writer that touches iTerm2 directly.
- **Plugin** (`beacon`): a Claude Code plugin reacting to hooks and slash commands. Resolves signals through a chain-of-responsibility engine, then invokes the CLI to surface results. Owns `mode` (with its note) and `activity`.
- **Shell integration**: a sourceable zsh snippet shipped with the plugin. It makes a plain shell a session of its own, keyed on its terminal device, and draws that session's state at every prompt with sequences any terminal takes: an OSC 0 title and a mode segment ending the prompt (§6.5). It reads the state files `beacon` writes; it calls neither the plugin nor the CLI.

The shell writes no user var, so the plugin's slots are its own, and an engaged pane's profile refuses the shell's title (TITLE-03), so the two never contend for a surface. The badge format (set once on the iTerm2 profile) consumes the relevant slots and re-evaluates whenever any var changes.

### 1.6 Provider

A function that attempts to derive a signal value from some source (file, environment, command output, user override). Each signal is resolved by walking a list of providers in priority order.

### 1.7 Chain of responsibility

For each signal, a list of named providers is consulted in order. The first provider that returns a non-empty value wins. The provenance (which provider supplied the value) is recorded for debugging.

---

## 2. Deliverables

beacon ships as three discrete deliverables. Section 3 organizes requirements around them.

| ID  | Deliverable | Form | Owns |
|:---|:---|:---|:---|
| **D1** | This specification | `SPEC.md`, copied to `docs/spec.md` at docs-build time and served as `/spec` | Requirements, architecture, scope. |
| **D2** | `beacon-iterm` CLI | A standalone executable on `$PATH` | Translating subcommands into iTerm2 control operations: escape sequences for painted surfaces, Apple Events for out-of-band actions like focus. Stateless; no Claude awareness. |
| **D3** | `beacon` Claude Code plugin | A plugin tree (hooks, commands, ambient rules, scripts, shell snippet, profile installer) | Hook handlers, COR resolver, slash commands, ambient rules, shell integration, profile installation. Calls D2 for every iTerm2 surface change. |

**Boundary discipline.** D2 has no knowledge of D3. D3 ships its shell snippet, which calls D2. D2 can be used outside Claude Code entirely (e.g. from CI scripts, ad-hoc terminal tools); that is the test of whether the seam is clean.

---

## 3. Functional Requirements (EARS): target-agnostic

These requirements describe what beacon does conceptually. They would apply unchanged to a non-iTerm2 render-target adapter (e.g. a future `beacon-tmux` or `beacon-kitty`). The iTerm2-specific implementation details are factored into §4.

| Namespace | Slice                                                       |
|:---|:---|
| `RES`   | Signal resolution model |
| `PROV`  | Provider chains |
| `HOOK`  | Claude Code hook event handlers |
| `OVR`   | User overrides (`set` / `clear`) |
| `STATE` | Declared modes, pause / resume semantics |
| `CMD`   | Slash command surface |
| `WIP`   | Cross-session introspection / export |
| `DUMP`  | Full-fidelity state backup / restore |
| `WATCH` | Live sessions view |
| `COLOR` | Human-readable output coloring |
| `FOCUS` | Dashboard-driven session focus |
| `FORGET`| Dashboard-driven session forget (state delete) |
| `PERF`  | Session-scan performance objectives |

### 3.1 Signal resolution (RES)

#### `RES-01`

The plugin shall resolve each *chained* signal (`project`, `task`, `url`, `icon`) via a chain of providers, returning the first non-empty value.

#### `RES-02`

The plugin shall record the name of the provider that supplied each chained signal's value, and expose it wherever that value is exposed (CMD-01, CMD-15). A resolved value alone is ambiguous: `task` can be byte-identical to `branch` because the branch name is the chain's third tier (PROV-02), so a consumer rendering both needs the provider to tell a deliberate label from a fallback.

**RES-03 (retired).** When no provider returned a value for `status`, the plugin used `idle`. `status` no longer exists; `activity`'s default is stated in RES-06, and `mode`'s is the absence of a mode.

#### `RES-04`

When no provider returns a value for `task`, the plugin shall treat task as absent (omit from displays, and emit `null` rather than `""` in the export surfaces).

#### `RES-05`

When no provider returns a value for `project`, the plugin shall use a non-empty placeholder so downstream rendering does not fail.

#### `RES-06`

The plugin shall resolve `mode` and `activity` **independently**, with no chain and no precedence between them. Each has exactly one writer (`mode` is declared, `activity` is observed), so neither has a tier to be outranked by. Absent state resolves to `dev` and `idle` respectively, and a stored value this version does not recognize resolves the same way as absent, so a name retired by a rename does not have to be migrated. Rationale: a single field merged by priority meant the declared value won and the observed one was thrown away, making `release · blocked` unrepresentable: a session could be shipping, or blocked on the user, but not both. It also forced every per-axis rule to name a value of the union: STATE-04 and STATE-12 each keyed on a single value of the merged field to say something about the mode axis alone, and now key on `mode` directly.

#### `RES-07`

A mode's note shall be stored as one value with the mode, not beside it. Entering a mode is the only thing that writes either, and leaving a mode drops both. Rationale: a note that can outlive the mode it annotates is a note that goes stale invisibly, and separate storage put the burden of clearing it on every mode setter, `clear`, `resume`, and the fresh-start wipe: six places that each had to remember.

### 3.2 Provider chains (PROV)

#### `PROV-01`

For `project`, the plugin shall consult providers in this order: user override, tack's repo label (`tack repo label <root> --json`, when tack is on `$PATH`), git remote origin (repo basename: the last path segment of the remote URL), project root directory name. The badge wants a short, scannable label; the owner-bearing identity (`gh:acme/widgets`) qualifies a deliverable as this project's or another's (STATUS-03). See PROV-06 for the final pwd fallback when none of these provide a value.

The tack label is the shortest name unique among the repos tack knows: the basename where it is unique (`widgets`), with as many leading path segments as it takes where two checkouts share one (`acme/web`, `globex/web`). Two sessions in same-named repos therefore read apart on the tab and in the sessions view, where a basename made them identical. Asking costs a python startup, more than a per-hook render can afford, so SessionStart asks once for the anchored project root and records the answer as `anchor.slug` (HOOK-08); the tier reads that record whenever the cwd is inside the anchored project, and asks tack directly for any other project. A repo with no origin remote has no label, and the chain continues to the git remote.

#### `PROV-02`

For `task`, the plugin shall consult providers in this order: user override, GitHub PR title (`gh pr view`), git branch name (when not in `{main, master, develop, trunk, HEAD}`), Claude Code's auto-generated `ai-title` (PROV-09), the command the session opened with (PROV-10). A Claude Code `/rename` (the `custom-title` signal, PROV-09) is *not* a distinct tier: it is shorthand for setting the task, so the harvest folds a changed `custom-title` into the `task` override (PROV-09), where it competes on equal footing with `beacon set task`; the most recent of the two wins, rather than `/rename` sitting permanently above or below the agent's label. `ai-title` is a machine guess used only when nothing stronger (not even a branch name) is available, so a session that never labels itself still carries a readable headline. The opening command is the weakest tier, below `ai-title`, because it names the session until Claude Code writes an `ai-title`, which for a session that opens with a slash command it does from 2.1.314 and often skipped before it.

#### `PROV-09`

The plugin shall harvest three Claude Code session signals from the session transcript, which records each as a dedicated JSONL record: `/color` (`agent-color`), `/rename` (`custom-title`), and the auto-generated `ai-title`. Claude Code fires no command hook for these slash commands, so the plugin reads the transcript tail (the same transport as WIP-11 / HOOK-03c) on every hook that carries a `transcript_path`, persisting the latest value of each as per-session state (`cc.agent_color`, `cc.custom_title`, `cc.ai_title`). A value scrolls out of the bounded tail window once set early in a long session, so a record type absent from the tail leaves its prior persisted value in place rather than blanking a still-current signal (mirrors WIP-11). When the harvested `custom-title` differs from the prior persisted value (i.e. the user issued a new `/rename`), the plugin shall also write it into the `task` override, so `/rename` behaves as shorthand for `beacon set task` (PROV-02); comparing against the prior value keeps the fold idempotent, so a later `beacon set task` is not clobbered back on the next harvest (the `custom-title` is then unchanged) and a `custom-title` absent from the tail neither blanks nor re-applies a still-current label. `ai-title` feeds the `task` chain (PROV-02) directly as the weakest tier; `agent-color` is sessions-view metadata only (WIP-13) and is never painted: beacon's tab color reports the activity (BADGE-09), a closed contract the user's aesthetic color must not override. This is a soft dependency on a Claude-Code-internal format: if a record type disappears the signal goes quiet, never crashing a hook. A fresh-start wipe (HOOK-08a) and disengagement (HOOK-09) both clear the harvested signals so a reused pane does not inherit a prior tenant's title or color.

#### `PROV-10`

When a session's first prompt is a typed skill or custom command, the plugin shall record it as the session's **opening command** (`/<command_name> <command_args>`, collapsed to one line and stripped of control characters, stored as `opening_command`) and offer it to the `task` chain as its last tier (PROV-02). The plugin shall read it from the `UserPromptExpansion` hook, which Claude Code fires only when a typed command expands into a prompt (`expansion_type: slash_command`), so built-in commands such as `/model` never reach it and an MCP prompt (`expansion_type: mcp_prompt`) is not recorded. The command is recorded only when it is the session's first human prompt, whichever of the two hooks fires first for it: `UserPromptSubmit` records a digest of the first human prompt (`first_prompt`) as it writes that turn (`latest_turn`, WIP-11), and the expansion hook takes its command as the first prompt when no turn is yet recorded or when its prompt matches that digest. Claude Code fires `UserPromptSubmit` first from 2.1.299 and fired the expansion hook first before it, so neither order may be assumed. A command typed later in the session is not recorded and does not replace the opener, since it is a step in the work the opener named: a commit command typed at the end would caption the session by its last chore. A user's `/rename` outranks it, as does `ai-title` once Claude Code writes one. A fresh-start wipe (HOOK-08a) and disengagement (HOOK-09) clear it and the digest, as they clear the harvested signals (PROV-09). Rationale: on the default branch nothing else names a session until Claude Code writes its `ai-title`, which before 2.1.314 it often skipped for a session that opens with a slash command; without this tier the tab carries line 1 alone. The command and its arguments (`/acme:fix #12`) say what the session was started to do, and the arguments tell two sessions of the same skill apart.

**PROV-02a (retired).** While a session worked in a different project root than its SessionStart anchor, line 1 of the tab named it as a location after the project (`beacon @ widgets`), through a `beacon_location` user var, with the task re-resolved at that directory. Claude Code's working-directory handling moved on, the marker stopped appearing in practice, and what it cost (a git probe per working render, a user var, a rule set for worktrees and scratch directories) outlived its use. The project stays pinned to the anchor (BADGE-02), so a mid-turn `cd` reaches no label.

**PROV-03 (retired).** `status` resolved through a chain of user override → hook signal → `idle`. That chain is what merged the two axes and let a declared mode discard observed activity; the fields now resolve independently and neither has more than one writer (RES-06).

#### `PROV-05`

When detecting project root, the plugin shall walk parent directories looking for any of `.git`, `package.json`, `Cargo.toml`, `pyproject.toml`, `go.mod`, `.hg`, `pom.xml`, `Gemfile`, stopping at `$HOME`. The first directory containing any marker (and within `$HOME`) is the project root.

#### `PROV-06`

When no provider in PROV-01's chain returns a value for `project` (no override, no tack label, no git remote, no project root marker found within `$HOME`), the plugin shall use the abbreviated current working directory as a spatial-context fallback: `$HOME` substituted with `~`. Examples:

```text
/Users/cpeterson/src          →  ~/src
/Users/cpeterson              →  ~
/tmp                          →  /tmp
```

The fallback is not parenthesized: it appears as a real path so it reads naturally in the badge alongside actual project names. The PROV chain order is therefore: override → tack label → git remote → project-root dir name → pwd fallback.

#### `PROV-07`

For `url` (the "best URL relevant to this session"), the plugin shall consult providers in this order, returning the first non-empty value:

1. **Announced URL**: the CR a sibling plugin announced during this session, recorded by the PostToolUse handler from a `codes.bridgeai.anchor/cr.created` or `codes.bridgeai.anchor/cr.updated` line in a tool's stdout (the suite's interop contract). Both keys, because a publisher announces one or the other per run and never both, so watching only the update would miss every freshly opened CR. The label prefers the announced `title` (what the forge probe two tiers down would have produced) and falls back to the `#<n>` derived from the URL, since an update reads its title back from the forge and can arrive with the field empty. Every announced value is stripped of control characters before it is stored: the label becomes OSC-8 link text (STATUS-02), where a BEL would terminate the sequence and an ESC would begin another, and the value reached beacon from a forge. The title is additionally capped to what a terminal row can carry; the URI is not, since a nested group or a long repo name puts a legitimate forge URL past that cap and a shortened URL resolves elsewhere rather than reading shorter. Stored with the project root it was announced in and returned only when the resolving directory shares that root, because this chain resolves against a directory it is handed rather than against the session, and session-scoped state alone would answer for an unrelated checkout. A resolving directory that is in no project (a workspace folder holding a checkout per repo, as a session started from `~/src/acme` is) also takes a CR announced from any root below it: it has no link of its own for the CR to take over, and the checkout the session opened a CR in is the work it is about. This tier is the only one told the answer instead of working it out; it covers a CR a publisher touched while the session was running and nothing else, which is what every tier below it is still for
2. **Tack-derived URL**: the route tack announced for this session (WIP-02), asked for by name. There is no correlation step and no `$PATH` probe ahead of it: with no announced route there is no question to ask, which is what keeps the dependency optional. From that route, an inner chain of:
   a. The route's first `status: in_progress` tack's `deliverable.url`
   b. The route's most-recently-updated `status: done` tack's `deliverable.url`
   c. The first `link.url` on any tack
3. **Forge probe**: when the git remote is on a recognized forge and the matching CLI is on `$PATH`, query the forge for an open PR/MR whose source branch matches the current branch: `gh pr list --head <branch>` for github hosts, `glab mr list --source-branch <branch>` for gitlab hosts. Returns the first match. Probes are silent on missing tool, unrecognized host, or failure
4. **Branch URL**: derived from the git remote: `<remote>/tree/<branch>` for GitHub-like, `<remote>/-/tree/<branch>` for GitLab-like (only when not on a default branch)
5. **Project URL**: bare git remote URL (e.g. `https://git.example/acme/widgets`)
6. **Empty**: when none of the above produces a value

The integrations with `anchor`, `tack`, `gh`, and `glab` are *soft*: beacon detects each at runtime and uses it if present. There is no hard dependency, no shipped tool code in beacon. Step 1 asks nothing of anchor beyond the line anchor already prints, so an absent anchor never fills that tier. Replacing step 2 or step 3 with another provider (Linear, Jira, GitHub Issues, custom) has no supported hook: the shell-side override retired with BADGE-08 once the shell stopped resolving URLs. The `url` override retired in 2.5.0 along with OVR-05: no live session carried one across three months of state, and a pinned URL outranked every tier beneath it, including the open CR the session was actually on.

#### `PROV-08`

For `icon` (the project's favicon, surfaced in the sessions view to distinguish work streams visually), the plugin shall discover the project's icon on disk: the first existing file among the conventional locations under the project root (`docs/favicon.{svg,png,ico}`, a Claude Code plugin's `.claude-plugin/icon.{svg,png}`, root `favicon.{svg,ico,png}`, the `public/` / `static/` / `app/` web roots, `assets/favicon.{svg,png}`, `.github/logo.png`, `icon.*` / `logo.*`), SVG preferred over raster within each location. The discovered path is anchored at SessionStart (HOOK-08) so the sessions view's commands read a known path rather than re-walking the tree on every request. A project with no icon at a known path resolves to no icon. The icon is sessions-view enrichment surfaced through `wip` / `serve` (WIP-01, WIP-08); it is never painted on a pane: §4.1 lists the painted surfaces, and this is not one. The `icon <path|url>` override retired in 2.5.0 along with OVR-05: no live session carried one across three months of state, and the icon reaches only the dashboard, so an override existed for a surface the terminal never shows.

### 3.3 Hook handlers (HOOK)

#### `HOOK-01`

When the user submits a prompt, the plugin shall set `activity = working`. The write is unconditional: it used to be skipped whenever a mode was set, because the mode would have discarded it anyway, so a session that submitted a prompt while releasing reported itself idle.

#### `HOOK-02`

When Claude finishes a turn (Stop hook fires) and `stop_hook_active` is not set, the plugin shall set `activity = idle`, or `background` when HOOK-02a applies. Rationale: a finished turn is calm, not user-blocking. Reserving `blocked` (red) for actual permission/idle prompts (HOOK-03) makes red high-signal ("this pane needs an answer right now"), so a glance at many panes distinguishes calm sessions from sessions truly blocked on the user.

#### `HOOK-02a`

When the Stop payload's `background_tasks` lists one or more tasks whose `status` is `running`, the plugin shall set `activity = background` in place of `idle` and record how many as `background`. `background` paints the `idle` color (BADGE-09). The count is reported while the activity is `background` and dropped once a later hook moves the session on. Pending wakeups (`session_crons`: `/loop`, ScheduleWakeup, cron) do not count.

Rationale: a session waiting on its own background build or subagent read the same as one waiting for the user's next prompt. Claude Code documents no hook for a background task finishing, but it needs none here: a finished task wakes the agent with a turn of its own, and that turn's Stop lists only what is still running, so the last wake-up lands on `idle`. A hook probe recorded the sequence: a Stop listing a shell and a subagent as `running`, the subagent's wake-up, a Stop listing the shell alone. The color stays `idle` because the session needs nothing from the user; the tab lead (TITLE-06) is what says it isn't ready. A recurring wakeup can sit for hours, and a mark that never clears stops meaning anything, so crons are left out.

#### `HOOK-03`

When Claude requests user attention (Notification hook, unmatched, whose payload names the kind in `notification_type`), the plugin shall set `activity = blocked`. The kinds that count as a request for attention are an explicit set: `permission_prompt`, `elicitation_dialog`, `elicitation_url_dialog`, and `idle_prompt`. Every one of them paints the same red tab. Beyond deciding whether the observation is recorded at all, the kind decides what the block waits on (HOOK-03g), and HOOK-03d reads it to drop an `idle_prompt` on a stood-down session.

A kind outside the set (`auth_success`, `agent_completed`, `push_notification`, `computer_use_enter` / `computer_use_exit`, the `quota_auto_resume_*` trio) reports something that already finished and shall change no state. The teammate kinds `worker_permission_prompt` and `agent_needs_input` are excluded for a different reason: they report that *another* session is blocked, where `activity` describes the pane the hook fires in (§1.3). That pane's own turn is still running, so red there would state something untrue about the session it is painted on. The set is an allowlist rather than a list of exclusions so that a kind Claude Code adds later paints nothing until beacon has decided what it means: red is the one color that claims the user's attention, and a session nobody is waiting on wearing it is what stops it meaning anything.

#### `HOOK-03a`

When any tool is about to run (PreToolUse) or has just returned (PostToolUse), the plugin shall set `activity = working`. This re-asserts working state mid-turn so the tab does not remain red for the rest of the turn while Claude is actively running tools and thinking. A declared mode does not suppress it: the two are separate fields (RES-06), so a releasing session that runs a tool reads as `release · working`, and the mode leaves the activity write in place.

#### `HOOK-03b`

When Claude requests user attention (HOOK-03), the plugin shall set a sticky `pending-attention` marker whose value is what the block waits on (HOOK-03g). The marker survives subsequent PostToolUse `working` writes and shall be cleared when the next tool actually starts (PreToolUse), when the user submits a prompt (UserPromptSubmit), or when the turn ends (Stop). While the marker is set, the resolved color state shall be `blocked` regardless of `activity` (BADGE-09a). Rationale: hook delivery is not strictly ordered, so a late PostToolUse for an earlier tool may arrive after a fresh permission-prompt Notification for a new tool; without the sticky marker, the badge would briefly flip back to `working` while the user is in fact still blocked.

#### `HOOK-03g`

The `pending-attention` marker shall record what the block waits on, in OSC 7501's `kind` names: `question` or `permission`. A PermissionRequest (HOOK-03e) for a tool that asks the user something (`AskUserQuestion`, `ExitPlanMode`) shall record `question`, and for any other tool `permission`. An `elicitation_dialog` or `elicitation_url_dialog` Notification shall record `question`. A `permission_prompt` Notification shall keep a kind already recorded, and record `permission` when there is none. An `idle_prompt` shall first clear the marker, whatever kind it records, and then record no kind. The kind is cleared with the marker (HOOK-03b).

Rationale: a question card raises PermissionRequest naming `AskUserQuestion`, and six seconds later a `permission_prompt` Notification that names no tool, so the Notification alone would call every question a permission. A hook probe recorded that sequence for a question card and for tool asks alike. An `idle_prompt` is the opposite case: it reports the prompt back with no dialog open, so a kind recorded before it is stale. Claude Code fires no hook when a turn is interrupted (Esc, or rejecting a permission prompt, which interrupts the turn), so no PreToolUse, Stop, or StopFailure clears that kind, and the `idle_prompt` that follows is the first hook to arrive. The kind is what lets the tab (TITLE-06) and the sessions view (WIP-01) say whether the session wants an answer or a decision, where the color says only that it wants the user.

#### `HOOK-08`

When a Claude session starts (SessionStart hook), the plugin shall capture the cwd Claude was invoked with as the session's **navigational anchor** (`anchor.cwd`), publish `beacon_project`, and persist the resolved URL as `resolved.url` / `resolved.url_label` for the status lines (STATUS-02). The plugin shall additionally record tack's repo label for the anchored project root (PROV-01) as `anchor.slug`, removing it when tack gives none; the resolved project name, preferring that label, as `anchor.project`; and the discovered project icon path (PROV-08) as `anchor.icon` per-session state. The anchor cwd is fixed at SessionStart and does not follow Claude's Bash subprocess cwd; what is read from the anchor (the branch the status panel shows, the resolved URL) may evolve (see HOOK-08b). Two of SessionStart's `source` values fire without a new `claude` invocation: `compact` (context rebuilt in place) and `fork` (a new id for the conversation already in the pane). A hook payload's cwd is Claude's own live process cwd, which follows the agent's navigation. For those the plugin shall keep the anchor it already holds and refresh only the links, as at Stop (HOOK-08b); a pane with no anchor yet takes the payload cwd whatever the source. Rationale: a session that compacts while the agent is working in a scratch directory it cd'd into would otherwise adopt that directory as its identity, which is the opposite of what the anchor is for.

#### `HOOK-08a`

When SessionStart fires with `source` of `startup` or `clear` (the two values that begin a session), the plugin shall clear stale per-session signals before publishing the anchor, specifically `override.*`, the declared `mode` (with its note), `activity`, the recorded `permission_mode` (PERM-01), `pending-attention`, a held review (CMD-33), `latest_turn`, the opening command (PROV-10), the harvested Claude Code signals (`cc.*`, PROV-09), the accumulated `deliverables` plus the `deliverables.dropped`, `deliverables.expanded`, and `deliverables.links` records (STATUS-03 / CMD-24, all scoped to one Claude session), the session's own `links` (CMD-34), and what a sibling announced about this session's work (`announced.cr`, `announced.delivered`, `announced.filed`: tier 0 is the CR announced *during this session*, and the landed set is what this session shipped). The announced route (`announced.route`) is kept: tack's `session.started` for the new session can land before this hook, and the record carries the session id it was announced for, so a stale one is discarded on read (WIP-02) rather than by the wipe. It shall also stamp `session_started_at`, the window STATUS-03 scopes acquisition to: the wipe empties the row and the stamp is what keeps acquisition from refilling it from the bound route's earlier work. Rationale: per-session state files key on the pane (the GUID of `ITERM_SESSION_ID`, §6.2), which outlives any single Claude session, so a fresh `claude` invocation or `/clear` in a pane that previously hosted a session ending mid-permission-prompt would otherwise inherit `activity = blocked` + `pending-attention` and render red. `resume`, `compact`, and `fork` are excluded: each continues a session already under way, so wiping there would drop the user's pinned label and the deliverables the session has accumulated.

#### `HOOK-08b`

On the Stop hook (end of each turn), the plugin shall re-resolve and persist `resolved.url` / `resolved.url_label` and the deliverables from the anchor cwd. `beacon_project` and `beacon_task` are owned by the engagement renderer (BADGE-02 / BADGE-12) and are not touched. Rationale: turn-by-turn the agent may create a branch, open a CR, or sharpen the URL provider's answer (e.g. the user pins a tack deliverable mid-session); these are narrowings of the session's identity, not subprocess drift, and the status lines should reflect them. The status panel reads the branch itself, from the anchor, on every poll (STATUS-06).

**HOOK-08c (retired in 3.0).** PostToolUse republished the status bar's branch slots after a git command that could move them. The status bar is gone (§4.4), and the status panel reads the branch from the anchor on every poll.

#### `HOOK-09`

When a Claude session ends (SessionEnd hook), the plugin shall disengage the pane (BADGE-14): blank the badge user vars, drop a caller's badge (BADGE-16), revert badge and tab color to default, hand the pane back to the profile it opened with (TITLE-04; blanking the badge user vars empties everything the managed name interpolates, so a pane left on that name renders the tab label and OS window title *blank*, which is broken rather than unmanaged), and remove the engagement marker and the resolved snapshot, so an exited session leaves the pane looking unmanaged rather than carrying its last-painted color and text. The plugin shall skip disengagement for the `clear` and `resume` end reasons: `clear` is immediately followed by a fresh SessionStart (HOOK-08a) that re-engages the same pane, and `resume` suspends the session expecting its state to persist. Rationale: the badge marks a live session; once the session is gone the shell's own title shows again (§6.5), but the shell per BADGE-02 never writes `beacon_project` / `beacon_task` or the badge color, so without this hook the last Claude-painted badge persists indefinitely. SessionEnd is best-effort: it does not fire on a hard crash or `kill -9`; HOOK-03c and the next session's HOOK-08a wipe remain the backstops for state a missed SessionEnd would leave behind. While `tab.rich` is on (TITLE-08) the plugin shall hand the label back by **unsetting** `beacon_label` and blanking `beacon_task_line`, `beacon_project`, and `beacon_task` in place of the session-name handback, since a rich tab sets no session name: line 1 then reads the terminal-set title.

#### `HOOK-10`

At SessionStart the plugin shall emit its bundled ambient rules to the session (proactive upkeep guidance such as keeping the session's work label current), so a session carries beacon's sessions-view hygiene without any user setup. The rules are beacon's own bundled content emitted as session context; they add no per-pane surface (they are not part of the §4.1 anatomy) and need no cooperation beyond what the model already does. Rationale: the sessions view is only as useful as each session's label (WIP-01, WIP-11); emitting the upkeep rule at session start is what makes beacon useful standalone, without the user having to wire the guidance themselves.

**HOOK-11 (retired).** Tack's session-close skill firing (a `Skill` tool call naming `tack:end`, or the typed slash command) entered `handoff` mode. It retires with the mode it was the only automatic writer of (STATE-14). Closing a work session is what tack's own route record already states, and a beacon mode that lasted until the next prompt reported it for one turn on a surface tack does not own.

#### `HOOK-12`

When SessionStart fires with a session-beginning `source` (`startup`) on a pane that is already engaged (BADGE-14) and whose state records a *different* Claude session id, the plugin shall treat the arriving session as a **guest** of that pane: it shall key its state to a bucket of its own, seeded `claude-session:<id>` (the form a non-iTerm session already uses, §6.2), record `guest_of` in that bucket so the guest's own later hooks resolve to it, and leave the host's anchor, signals, focus handle (FOCUS-02), and engagement marker untouched. `clear` is excluded: there it is the incumbent restarting itself, and HOOK-09 skips disengagement for `clear`, so the marker is still down and the recorded id is still the old one, which is exactly a guest's shape. Rationale: state keys on the pane GUID (§6.2), which a `claude` spawned from inside a live session inherits through `ITERM_SESSION_ID`, so without this the guest's SessionStart wipes the host's signals (HOOK-08a) and repins the host's anchor onto wherever the guest was launched, and the host renders that as its own identity for the rest of its life, a session working in a repo reporting a scratch directory as its project. A pane whose session died without a SessionEnd keeps its engagement marker, so the next session started there reads as a guest and takes a bucket of its own; that costs one stale row until `prune`, where the reverse error costs a live session its identity. A guest with no terminal of its own (a `claude` started from the host's Bash tool, whose writes would reach the pane only through `beacon-iterm`'s nearest-ancestor fallback, which is the host's terminal) shall make no writes to the pane: no user vars, tab color, badge, session name, or profile swap, so the host's surfaces stay as the host left them. The host's next hook could not repair them, since `apply()` re-emits the label only when the host's own resolved values change. A guest that has a terminal of its own is a real session in a pane whose last session left its marker behind, and it paints that pane. Whether a guest has a terminal is decided at each of its SessionStarts, so a session first run from a Bash tool and later resumed in a pane of its own paints there, and recorded beside `guest_of`: a `beacon set` from the guest's Bash tool has no terminal of its own either way.

#### `HOOK-13`

When a skill beacon subscribes to is invoked, the plugin shall enter the mode that skill's phase declares: `anchor:release` (and the bare `release`) entering `release` mode. The plugin shall resolve the invocation from **both** shapes it arrives in: the `Skill` tool call an agent invocation emits, read at PostToolUse from `tool_input.skill`, and the typed slash command, read at UserPromptSubmit from the head of the prompt's first line, since Claude Code expands a typed skill's body straight into the prompt and emits no tool call at all. A command merely mentioned mid-prompt, and a longer name sharing a subscribed one's prefix, declare nothing. The reaction is skipped when the session already holds that mode, so a repeat cannot drop a note the user set with it (RES-07); it writes only the mode axis, leaving activity to the hooks (RES-06). Rationale: `release` is a phase a session visibly enters and its glyph is the mode's only cross-tab surface (TITLE-06), but entering it depended on the agent remembering the `keep-session-labeled` guidance (HOOK-10) mid-release. Subscribing to the invocation moves that from cooperation to observation, and it needs none from anchor, which carries no knowledge that beacon exists. This is the mechanism the retired HOOK-11 used, restored on a mode that persists until it is left rather than one auto-resume dropped a turn later; reading only the tool-call shape is what left that subscriber inert for every release a human typed.

#### `HOOK-13a`

When anchor's `release.created` announcement (with a `uri`) is read from a tool's output and the session holds `release` mode, the plugin shall move the session to `done` (STATE-09), dropping the release's note (RES-07). The release is still recorded as a delivered deliverable (STATUS-03 *Delivered*), so its link stays on the status lines. A session in any other mode keeps it, `dev` included, and the off switches cover the exit as they cover the deliverable (HOOK-18): `beacon.subscribe.anchor.release-created` set to `false` records neither. Rationale: HOOK-13 enters the phase off the skill's invocation, but nothing left it, so a finished release kept its `🚀`, its ribbon, and `releasing` in the footer until someone ran `resume`, reporting a flow in progress that had already shipped. The announcement is the release flow's last fact, published only once the forge reports the release, so it marks the end the way the invocation marks the start, and needs no more cooperation from anchor than HOOK-13 does. It lands in `done` rather than `dev` because a shipped release is usually the session's last work, and `done` is where the panel offers to clear it (STATUS-10); a session that carries on leaves it with `resume`. A release that publishes no forge release announces nothing and leaves the mode to `resume`, as before.

#### `HOOK-14`

At SessionStart the plugin shall report, as session context, every installed entry point that no longer reaches the loaded plugin root: the `beacon` wrapper on `$PATH` (CMD-13), and the `.zshrc` `source` line (CMD-08). Through 2.x a third, the switcher keys baked into the dynamic profile, was checked too; the profile carries no path since FOCUS-07 retired. Each is compared by the `scripts/beacon` **path** it reaches, and reported under that path rather than per surface, since one `install` writes them all from one root and they therefore drift together. A path that no longer exists shall be distinguished from one that does: the first names surfaces that now do nothing, the second surfaces running an older version's code. The report shall name `/beacon:install-beacon` (CMD-26) and say why the shell's own `install` cannot serve: run through the stale wrapper it re-points every surface at the path it already names. The report shall go out on both channels a SessionStart hook has. `additionalContext` reaches only the model, which is free to answer the prompt in front of it and never mention what it read, so the finding shall also go out as `systemMessage` (the one hook output Claude Code renders to the user), carrying, on one line, that the install is out of date and the command that repairs it. That line shall say neither which entry points are behind nor how many: whoever is at the keyboard need not know that beacon installs a CLI and a `.zshrc` line, and one command repairs all of them whatever the mix. Nor shall it name a version, which cannot carry the distinction: a marketplace copy and the checkout that supersedes it declare the same one. The per-surface detail goes to the two readers who ask for it: the context carries the breakdown and the reason the model cannot run that command itself, and `doctor`'s entry-point row (§6.10) names each surface that is behind alongside the root it is pinned to. Neither shall instruct the other's reader: a context that asks to be relayed is a request, not a channel, and was skipped by the model it asked. A surface that was never installed contributes nothing, since absent is not stale; a path under a git checkout is how beacon is developed and shall be reported only once it is gone. Where the loaded plugin root is outside the plugin cache (a session started with `--plugin-dir`), only a gone path shall be reported: that session pins its own copy, and the surfaces reach the marketplace install every other session runs. The check shall never disturb the session: an unexpected failure is recorded to the error log (DIAG-04) and nothing is printed.

Rationale: Claude Code updates the plugin in the background, so new code arrives with no action from the user while every path baked at install time stays behind, and once the superseded version's directory is reaped, those paths reach nothing at all. Comparing **paths** rather than `beacon --version` is what makes either state visible. The hook environment sets `CLAUDE_PLUGIN_ROOT` and the script prefers it over its own location (§6.2), so a stale wrapper reads the *current* manifest and reports the version it is being compared against, equal at every amount of drift. A reaped root is worse: `--version` then prints nothing, leaving nothing to compare, so the check went quietest exactly where the CLI was most broken. The path comparison also reaches the two surfaces a version never could, the `.zshrc` line and the profile buttons, which is what the wrapper-only nudge kept missing (CMD-13).

#### `HOOK-16`

When a turn ends on an API error (StopFailure hook, which Claude Code fires in place of Stop), the plugin shall set `activity = error`, record the payload's `error` type as `stop_error` (`unknown` when absent), and clear the `pending-attention` marker. `error` paints the `blocked` color (BADGE-09). The error type is reported while the activity is `error` and dropped once a later hook moves the session on; `clear` (OVR-04) drops the activity like a stuck `blocked`.

Rationale: without this hook a session whose turn failed reads `working` until the next prompt, since Stop never fires for it. A stopped turn won't resume until the user retries, waits out a limit, or signs in again, so it claims the same attention a block does. The type tells the user which of those it is.

#### `HOOK-17`

When the output of a Bash tool call carries anchor's `attention.requested` announcement with a `target`, the plugin shall hold a review of that target (CMD-33), with the announcement's `skill`; a request with no target holds nothing. When the response of any tool call carries anchor's `attention.released` announcement, the plugin shall drop the review it holds. When a submitted prompt carries `<task-notification>` blocks and a review is held, the plugin shall read the last 64 KiB of each `<output-file>` the blocks name, and drop the review when one carries the release; a file it cannot read shall be recorded to the error log (`review.output-file`) and skipped.

Rationale: anchor states a review's span rather than painting it, and beacon renders it, so neither plugin names the other's internals. The request comes from a foreground step before the viewer opens, because a background call's output reaches a hook only once the review is over; arriving at PostToolUse, it paints the tab before the next tool call opens the split that copies the tab's name. The release comes with the verdict, which an agent reads with whichever tool it chooses (Bash, a task-output tool, Read), so it is read from every tool's response. An agent told that the background review finished need not read its output at all, though, and while other background work runs no Stop drops the review either (CMD-33), so the notification's output file is the one place the release is sure to be. The tail suffices because the release is the review's last line, and bounds what a hook reads from a file that can run long. A release seen early, in a file someone printed, only clears the mark sooner; a request is read from Bash output alone, so a document quoting one holds nothing.

#### `HOOK-18`

The plugin shall let the user turn off what it does with a sibling's announcement, per bridge.ai SWITCH-01..03 and SWITCH-06 ([SPEC.md](https://github.com/chris-peterson/claude-marketplace/blob/main/SPEC.md)): `beacon.subscribe.<publisher>` set to `false` ignores every key that plugin announces, and `beacon.subscribe.<publisher>.<entity>-<event>` one key, such as `beacon.subscribe.anchor.cr-created`. The switches are read in the repository the tool call ran in, so a repository's value overrides the global one, and they cover every path an announcement reaches beacon by, including anchor's `attention.released` read from a non-Bash tool or a finished task's output file (HOOK-17). Every value decoded from an announcement shall be stripped of C0, DEL, and C1 control characters before it is stored or rendered, per bridge.ai SUB-09.

Rationale: beacon reacts silently (it records and repaints, and prints nothing), so the switch is documented here and on the suite's events page rather than named in output (SWITCH-05). A user who doesn't want a sibling's CR on the status line, or anchor's review span painting the tab, had no way to say so short of disabling a plugin.

#### `HOOK-01a`

When the user submits a prompt that begins with a fresh-start slash command (currently `/recipe`), the plugin shall apply the same wipe as HOOK-08a before processing the prompt's `activity = working` (HOOK-01). Rationale: in-session commands that re-bootstrap context are not surfaced to hooks as a SessionStart event, so without this, signals from the prior task would contaminate the new context. The set of fresh-start commands is a tunable list maintained alongside the hook handler.

#### `HOOK-15`

At SessionStart the plugin shall record the terminal device of the pane the session runs in (on macOS a `/dev/ttys*` path), found the way the CLI finds it (CLI-21), and remove the record when it can find none. Disengagement (BADGE-14) shall remove it too, so a session that has ended leaves no pane for the sweep to render to. Rationale: every other writer of a pane's surfaces runs inside that pane and reaches it through its own controlling terminal. The idle sweep (WIP-21) runs in `serve`, which has none, so it needs the pane's terminal named. SessionStart is enough because a pane's terminal device does not change for the life of the pane.

#### `HOOK-03c`

When the resolved color state would be `blocked` because of `pending-attention` or `activity = blocked`, the plugin shall consult the session's transcript (path captured from any hook payload's `transcript_path`). If the most recent assistant message text matches an idle pattern (currently `^\s*ready\b`, case-insensitive), the plugin shall clear the stale markers and re-resolve. Rationale: HOOK-03b's natural clears (Stop / PreToolUse / UserPromptSubmit) are not always reachable: a session killed mid-permission-prompt leaves the markers behind with no hook firing to clear them. The transcript is the ground truth for whether Claude actually finished a turn; the heuristic forgives the missing Stop without requiring it. When the heuristic doesn't apply (no transcript, non-matching text), the user can fall back to `clear` (no field, OVR-04) for an unconditional reset to calm defaults.

#### `HOOK-03d`

When the notification kind is `idle_prompt` and the declared mode is stood down (STATE-15), the plugin shall write neither `activity = blocked` nor the `pending-attention` marker. Where the `idle_prompt` cleared a marker that was set (HOOK-03g), it shall set `activity = idle` and render, so the tab leaves the block it ended. Every other attention kind (HOOK-03) shall apply in every mode, stood down or not.

Rationale: a stood-down session sits at an idle prompt *by definition*, so the idle timer is guaranteed to fire on it. Red would be the resting state of every parked tab rather than a signal, and it would report the one thing its user already knows, since they are the one who parked or finished it. Every other attention kind is the opposite: something is blocked on a decision the user has not made, which is exactly what red is for. That asymmetry, not the mode, is what selects the one exception.

This is **not** a precedence rule between the axes (RES-06). The mode does not outrank `activity`, and nothing consults the mode when mapping activity to a color; what is dropped is a single observation that carries no information, before it is ever recorded. `release` and `retro` are active phases, so an idle prompt in either is real news and still paints red.

The payload names the kind: `notification_type` is a required field on Claude Code's Notification hook input, present on every delivery. So one unmatched entry in `hooks/hooks.yml` (and its `hooks.json` projection) carries every kind to the handler, which reads the field. Matching on the kind in the wiring instead would hide from the handler every kind the wiring did not name, which is what left an MCP elicitation, a parked teammate worker, and a stalled message unpainted while the session sat blocked on the user.

#### `HOOK-03f`

When the notification kind is `idle_prompt`, the tab look is `modern` (TAB-05) or `tab.rich` is on (TITLE-08), and the session has a recorded iTerm2 pane handle (FOCUS-02), the plugin shall write neither `activity = blocked` nor the `pending-attention` marker. Where the `idle_prompt` cleared a marker that was set (HOOK-03g), it shall set `activity = idle` and render, so the tab leaves the block it ended. Rationale: under the modern look, and on a rich tab, whose task line takes Claude's status color whatever `tab.look` says, iTerm2 already shows a finished turn as Claude's green `done` until the user types, so the idle timer adds nothing to that tab but red, and red on every finished session is what made it stop meaning "needs an answer". A session with no iTerm2 pane has no tab showing `done`, so the observation still counts there and still reaches the sessions view.

#### `HOOK-03e`

When Claude Code raises a permission request (PermissionRequest hook, unmatched: every tool), the plugin shall apply HOOK-03 and HOOK-03b: `activity = blocked` plus the sticky `pending-attention` marker. It shall read the tool name only to record what the block waits on (HOOK-03g), consult the declared mode not at all, and emit nothing on stdout: PermissionRequest is a decision hook, and a body on that channel would start allowing and denying tool calls.

Rationale: HOOK-03's Notification does not accompany the prompt. Claude Code arms a timer when the ask opens and reports it only once the prompt has gone unanswered (measured at six seconds for a plan card and a question card alike), by which point HOOK-03a's PreToolUse has already written `working`. The tab therefore reads busy for the whole window a session is in fact blocked, which is the state a glance across panes most needs to see. PermissionRequest fires in-band with the ask and closes that window.

The two do not make each other redundant. The Notification is the only signal for `idle_prompt`, which no permission request precedes; PermissionRequest is the only one that arrives when the block does. Only a call that opens an ask reaches this hook, so it does not repaint the tab on calls an allow rule decides outright. HOOK-03d does not apply here: it drops an `idle_prompt` observation, and a permission request is the case it exempts in every mode.

### 3.3a Observed permission mode (PERM)

The permission mode is the user's own Claude Code keystroke, not a beacon concept: beacon only reads it, and reads one distinction out of it. It is the third **observed** axis alongside `activity`, and it re-routes the two tab channels rather than arbitrating with either (§4.1).

#### `PERM-01`

The plugin shall record the permission mode Claude Code reports in every hook payload's `permission_mode`, and shall derive one boolean from it: whether the session is in **plan mode** (`permission_mode: plan`). The other values (`default`, `acceptEdits`, `auto`) differ only in how often the session stops to ask, which no beacon surface answers; plan mode changes what the session *is*, which every surface does. A payload carrying no `permission_mode` shall leave the recorded value in place rather than reading as "not planning". This is the same rule the transcript harvest follows (PROV-09). A fresh-start wipe (HOOK-08a) clears it, so a reused pane does not inherit a prior tenant's plan mode.

Rationale: entering and leaving plan mode fires no hook of its own (it is a keystroke between turns), so the next hook of any kind is the observation point. Every payload naming the mode in force is what makes this observation rather than cooperation: no skill has to announce a plan phase, and the axis needs no writer of beacon's own (contrast HOOK-13, which subscribes to a skill because a *mode* has no observable signal). It is read from the hook payload and not the transcript, so it costs no file read on the hot path.

#### `PERM-02`

The permission axis shall paint **no terminal surface**. It is recorded (PERM-01) and published to the sessions view (WIP-01, WIP-12), where a card and a row have the width for the word `plan`; the tab says nothing about it.

Rationale: the tab has two channels and **color is the only pre-attentive one**: the only signal a user reads across every tab at once without scanning each. That makes it the scarce resource, and it answers the one question worth answering in parallel: *does this session need me?* The glyph slot is serial by nature and carries the declared mode. Neither is free for a third axis.

The activity color also tells the truth about a planning session without help: it is genuinely working while it researches, and genuinely blocked when a plan is waiting on the user. What made a planning session unpleasant to look at was **loudness, not inaccuracy** (full-strength color across a full-bleed tab), and TAB-04's area weights address that directly, for every state rather than one.

A mark for plan mode on the glyph slot stays open. It is not taken here because the slot holds one value, the declared mode already claims it, and a mark introduced before the vocabulary settles is harder to withdraw than to add.

### 3.4 User overrides (OVR)

#### `OVR-01`

When the user invokes `set <field> <value>`, the plugin shall persist the value as an override for that field. Valid fields: `project`, `task`.

An override exists only where a provider chain sits beneath it: that is what the tier is *for*, and what makes the `override.` prefix meaningful rather than decorative. The two state axes have one writer each and no chain (RES-06), so they take no override tier and are stored under their own bare names. `url` and `icon` had chains but retired their overrides in 2.5.0 (see PROV-07, PROV-08): no live session carried either across three months of state.

#### `OVR-02`

A user override shall always win over auto-detected values for the same signal.

#### `OVR-03`

When the user invokes `clear <field>`, the plugin shall remove only that field's override.

#### `OVR-04`

When the user invokes `clear` with no field, the plugin shall remove all overrides for the session, leave any declared mode (dropping its note with it, RES-07), and drop sticky red markers (`pending-attention`, and `activity` if equal to `blocked`). Rationale: `clear` is the user saying "return this pane to calm defaults"; a declared mode, pending-attention, and a stuck `blocked` all belong in that set of transient state to wipe. Leaving them would keep the tab red on a session the user has just told us is calm. If the session is genuinely blocked, the next Notification re-asserts both. `clear <field>` remains overrides-only.

**OVR-05 (retired).** The `icon <path|url>` override was a dedicated command outside the `set <field>` set. No live session carried one across three months of state, and the icon reaches only the dashboard (PROV-08), never a terminal surface, so the override let a user pin a value they could not see. Auto-discovery is unchanged.

### 3.5 Declared modes (STATE)

Pause is not a separate concept; it is one of the modes a session can declare, alongside `release`, `retro`, and `done`; `dev`, the absence of a mode, is the default. Every mode owns a tab glyph (TITLE-06) and a footer label, every mode but `retro` a ribbon hue (STATUS-09), and accepts an optional note stored with it (RES-07). Activity is not settable here: it is the hooks' to report (RES-06). Skill plan/review signaling is gone with stage (see §3.6).

#### `STATE-01`

When the user invokes `status <mode> [<note>]`, the plugin shall persist `<mode>` and its `<note>` as one value. `<mode>` must be one of `dev`, `pause`, `release`, `retro`, `done`. `dev` leaves the current mode, storing nothing: the absence of a mode is its only representation on disk, so "no mode" has exactly one form for a reader to recognize.

An activity value (`idle` / `working` / `blocked` / `error` / `background`) shall be **rejected** with an error naming the modes. Rationale: the verb accepted all eight values while the two axes shared a field, and pinning an activity above the hooks is what produced the failure this split removes: a declared value outranking the observed one indefinitely. Live state carried thirteen such pins, most 77–90 days old, and eight of them contradicted the live hook signal: tabs painted `working` while the sessions beneath were blocked on the user.

#### `STATE-02`

The plugin shall persist a mode's note as part of the mode (RES-07) and expose it in the cross-session export (WIP-01) so the sessions view and dashboard can surface it. The note shall not write a `task` override; the task slot keeps whatever it had. Rationale: a note is typically a sentence or longer, and reusing it as the task signal overflows the tab. The note surfaces in the status panel (STATUS-01, STATUS-09) and the sessions view, and on line 2 of the tab only for a stood-down mode (TITLE-05a); it never replaces the task in state.

The note is **not** general session recall context, and STATE-02 no longer claims it is. That role belongs to `latest_turn` (WIP-11), which is derived from the transcript with no agent cooperation and covers most sessions where the note covered a handful, and every note observed in live state was a mode's own annotation, never a free-standing recall aid.

**STATE-03 (retired).** Setting `status paused` snapshotted the resolved project and task into overrides so the identity held still while the session was parked, and STATE-05 then *preserved* them through auto-resume. One pause therefore pinned a session's identity permanently, above every provider (OVR-02). Live state showed the cost: tasks pinned to branch names the session had long since left, and project labels a version and a half stale, all indistinguishable from labels a user chose. The stability it bought is already provided by the last-rendered snapshot the sessions view reads (WIP-01), a record that cannot outrank a live provider.

#### `STATE-04`

When the user submits a prompt and the declared mode is `pause`, the plugin shall leave that mode (dropping its note with it) before processing the prompt's activity write. `release`, `retro`, and `done` are not auto-left: they are deliberate declarations the user expects to persist until explicitly ended. A prompt the harness injects (a leading angle-bracket tag, such as `<task-notification>` when background work finishes) is not the user submitting and leaves the pause in place. Rationale: pause means "I'm stepping away", and a returning prompt is the natural resume signal for that and nothing else; a background shell or agent finishing after the user parked the session would otherwise end the pause before they came back.

In a plain shell (§6.5) the returning prompt is the next command: when a command line is about to run and the shell's declared mode is `pause`, the shell integration shall leave the mode before it runs, as `status dev` does. A command line led by `beacon` doesn't count, so the command that set or reads the pause keeps it.

**STATE-04a (retired).** A prompt whose leading text matched a pause-intent pattern (`brb`, `stepping away`, `break 'til 4`, …) applied the full pause flow with the prompt as its note. Across three months of live state it authored **zero** of the notes on disk: every one came from an explicit `pause` / `release` / `retro` / `done`. Its two headline triggers had also come to mean the opposite thing: an agent instructed to keep working unattended while the user steps away would have its pane parked, marked `⏸`, and exempted from the sessions view's activity window (WIP-03) at exactly the moment it was working hardest with nobody watching.

**STATE-05 (retired).** Auto-resume preserved the `project` and `task` overrides STATE-03 froze. Preserving them is what turned a pause-scoped snapshot into a permanent pin; with STATE-03 gone there is nothing to preserve.

#### `STATE-06`

When the user invokes `resume`, the plugin shall remove all overrides and leave any declared mode. Activity is untouched: it belongs to the hooks, and the next hook restates it.

#### `STATE-07`

`pause [<note>]` shall be a synonym for `status pause [<note>]`. `resume` (STATE-06) is the natural inverse for both surfaces.

#### `STATE-08`

`retro [<note>]` shall be a synonym for `status retro [<note>]`, the entry point a session or skill uses to declare a post-work follow-up / retro phase (TITLE-06). Unlike `pause` it shall not auto-resume on the next prompt (STATE-04 covers only `pause`); it persists until `status dev` / `resume` (STATE-06) or session end. The optional note rides the mode (STATE-02) and surfaces on the status panel's line 1 (STATUS-01) and in the sessions view.

#### `STATE-09`

`done [<note>]` shall be a synonym for `status done [<note>]`, the entry point a session or skill uses to declare the session complete and ready to hand off to another (STATUS-09); it is the terminal counterpart to `retro` that a closing-out skill reaches for instead of `pause`. Its lifecycle matches `retro` (STATE-08). Additionally, per STATE-12, `done` suppresses the task slot.

#### `STATE-10`

`pause` shall accept a `--clear-screen` flag that, after applying the pause (STATE-07 / STATE-01), additionally clears the session's terminal screen **and** scrollback (the Cmd+K / "Clear Buffer" equivalent) for a clean stand-down (e.g. the retro launcher parking a spent session). The clear is a terminal-control operation the iTerm2 adapter owns (a `clear-screen` CLI subcommand emitting `CSI H` + `CSI 2J` + `CSI 3J` straight to the controlling tty), so it reaches the pane even when the caller's stdout is captured, which is the constraint that stops a Claude agent from clearing its own buffer. It shall degrade gracefully: where no tty is reachable the clear is skipped and the pause still applies (no error). The sequence is the standard one every terminal answers, so the clear is not conditioned on which terminal is attached; sniffing for iTerm2 would buy nothing and is the one thing this path has no other reason to do. The flag is `pause`-only and does not touch the `clear` subcommand's meaning (which clears overrides, OVR-03), nor the badge/scrollback of any other session.

#### `STATE-11`

`release [<note>]` shall be a synonym for `status release [<note>]`, the entry point a session or skill uses to declare a release / ship-it flow in progress (STATUS-09). Its lifecycle matches `retro` (STATE-08), with one exit `retro` lacks: the release's own announcement moves it to `done` (HOOK-13a).

#### `STATE-12`

While the declared mode is `done`, the plugin shall suppress the `task` slot (the tab and sessions view show no task) while leaving `project` resolved as usual (BADGE-02). Where the mode carries a note, line 2 of the tab shows that note in the slot this rule empties (TITLE-05a); the task suppression itself is unchanged, and a `done` session with no note shows its project alone. The suppression is presentation-only and reversible: it is applied at resolve time from `mode`, not by deleting any `task` override, so leaving the mode restores the prior task. Rationale: a session that has declared itself complete has no active task to caption; dropping the task while keeping the project reads as "this project's work here is finished." This is one of the three rules that had to name a value of the merged field to say something about one axis; it now keys on `mode` directly (RES-06).

#### `STATE-13`

The **mode name** is the vocabulary the CLI, slash commands, sessions view, tab glyphs, and status panel all speak: one name per SDLC phase a session moves through (§1.3). The plugin shall define every mode's glyph (TITLE-06), footer label and ribbon hue (STATUS-09) in one place, `MODE_SPECS`, keyed by the mode list itself, and no call site shall name a hex or a glyph directly, so a hue, a label, or a glyph is retuned in one place and a mode cannot be half-declared.

Through 2.x the table also named a dynamic profile per mode, with the background and watermark it painted (RENDER-05, retired). 3.0 dropped them, so a mode no longer names anything iTerm2-specific.

**STATE-14 (retired).** `handoff` marked a session mid-transition to another tool, skill, or session. The distance between it and `done` was a single turn of auto-resume, and the phase it named (a work session closing out) is what `done` already says and what the route tracker records durably. It leaves the mode vocabulary at the four phases a session visibly moves through, plus `dev`.

#### `STATE-15`

Each mode shall declare whether it means the session is **stood down** (at a halt) rather than in an **active phase**, as a `stood_down` attribute on its `MODE_SPECS` entry: true for `pause` and `done`, absent for `release` and `retro`.

The attribute lives on the canonical table for the same reason the glyph and the hue do: no call site shall name the stood-down modes by hand, so a mode added later answers the question for itself instead of being forgotten at each reader. Two behaviors read it, the note on line 2 (TITLE-05a) and the dropped idle prompt (HOOK-03d), and they arrived at the same two modes from unrelated directions, which is what makes this one attribute rather than two coincidences. `pause` is a user halt and `done` is a completed session; both describe a session nothing is expected of. `release` and `retro` describe work in progress in a particular phase.

#### `STATE-16`

While the idle sweep runs (WIP-21) and auto-pause is on, a session shall be **parked** when all of the following hold: it declares no mode (the `dev` cycle), its activity is `idle`, `blocked`, or `error`, and it has recorded no state for longer than the park window. Parking shall pause the session (STATE-01) with a note saying how long ago the session last recorded state, in coarse buckets: `for >` the park window until an hour has passed (`for >30 min`), `for >1 hr` later the same day (or `for >` the window, when the window is longer), `since yesterday` on the previous calendar day, `for >1 day` under a week, and `for >1 week` after that (`inactive for >1 hr`), so line 2 of the tab says why the session is paused and for how long (TITLE-05a). It shall record with the mode that the sweep set it and the time the note is built from (RES-07), and every surface that draws a mode shall draw a pause the sweep set with `MODE_SPECS`' `inactive` look in place of the user's: `💤` on the tab (TITLE-06), the slate ribbon and the `inactive` label in the status panel and Claude Code's footer (THEME-02a, STATUS-09, the ribbon's note dropping its own leading `inactive`), and the same glyph and hue in the sessions view. It stays the one `pause` mode, with the same behavior: the activity beneath it is `idle` whoever set it, which is also the only word OSC 7501 has for it, and the look is what tells a derived park from a deliberate one. The `wip` and `json` mode tuples carry it as `inactive` (WIP-01, CMD-15), and on each later sweep rewrite and render the note of a park it made when its bucket has changed. It shall clear its `pending-attention` marker, return its activity to the default `idle`, and render the result to its pane (WIP-21). Auto-pause is off by default. It is turned on by `auto_pause` in the user config file, which holds the window in the `--since` duration grammar (WIP-05); unset or `off` parks nothing, and a malformed value shall be recorded to the error log (`config.auto_pause`) and read as off.

A parked session shall leave its pause on the first hook it records other than Notification or PermissionRequest, before that hook's own writes, as STATE-04 orders them. A pause the user declared keeps STATE-04's rule.

Rationale for the wider exit: a session parked while blocked on a question or a permission prompt resumes when the user answers, and answering is a tool result, not a prompt, so it fires no UserPromptSubmit. The next hook is the tool's PostToolUse, which Claude Code documents as firing after a tool call succeeds. A hook probe on this path recorded PreToolUse and PermissionRequest arriving with the prompt, AskUserQuestion included, the `permission_prompt` notification six seconds later, and nothing more until the user answered. Under STATE-04 alone the session would keep ⏸ while working and then, being paused, drop its next idle prompt (HOOK-03d), hiding a session the user had just taken back up. The two excluded hooks are the session asking rather than the user answering. A declared pause can't take the wider exit: the tool hooks of the turn that runs `/beacon:pause` would end it at once.

The sweep shall leave three kinds of session alone:

- A session whose activity is `working`. One long tool call fires no hook for its whole run, so an hour of silence there is a session at work.
- A session that declares any mode, `pause` included. `release`, `retro` and `done` are declarations the user made, and replacing a pause would drop the note the user gave it (RES-07).
- A session with no pane to render to (no recorded terminal, HOOK-15, or one that no longer exists). Its state is left as it was, so the sessions view and the pane never disagree.

Rationale: a user works two or three sessions at a time. Painting every waiting session in the attention color regardless gave the strip a uniform urgency the tab order already contradicts, since the order is where the user keeps priority. Parking takes a session the user has set aside out of the attention channel without asking them to do it. A window of an hour matches the long prompt-cache lifetime: past it, the cache is cold, so answering the session sooner saves nothing.

A session that stopped on an API error (HOOK-16) is parked too: the error is a wait on the user like any other, and one left past the window is one the user has set aside. Clearing the wait, or the error, is a retraction, not a pinned activity (RES-06): it writes the default a Stop would write, the same step HOOK-03c takes for markers no hook will clear, and the next hook restates the real activity. The retraction covers a pending permission prompt or question too. A parked session is one the user chose not to attend to within the window, and a wait that paints the attention color is exactly what parking removes. The prompt is still there when the user returns to the pane. HOOK-03d keeps the parked session from turning back to `blocked` on its idle timer.

#### `STATE-17`

When auto-pause is on (STATE-16) and no `beacon serve` answers on its loopback port, the plugin shall say so at each session's start and in `doctor`. At SessionStart the finding shall go out on the same envelope as HOOK-14's, a `systemMessage` line naming the remedy (`beacon: beacon serve install  # auto-pause is on, but nothing is running it`) and context giving the reason and the way to turn the setting off; when both findings hold they share the one envelope, a line each. `doctor` shall add an `auto-pause` row: the window and that `serve` runs it, or a warning that nothing parks and the command that fixes it. With auto-pause off, neither says anything. The probe is a loopback connect with a short timeout, so a session start with nothing listening pays only the refused connection.

Rationale: an idle session fires no hooks, so the sweep lives in `serve` (WIP-21), and auto-pause depends on a process the user may never have installed or may have lost to a reboot. `config auto-pause` warned once, when it was set; a setting that silently does nothing afterwards reads as a broken feature rather than a stopped service.

### 3.6 Skill responsibilities (SKILL)

**SKILL-01, SKILL-02, SKILL-03 (retired).** The plugin ships no skill. The two conventions the skill carried (don't set what the hooks own, and don't narrate a beacon invocation) are stated in the `keep-session-labeled` ambient rule (HOOK-10), which is in context from SessionStart rather than waiting on a skill the model had to decide to load. The freshness check (SKILL-03) was already the hook's job: `hooks/cli-freshness.sh` runs it at SessionStart on every session (CMD-13, Architecture Rule 11), where the skill's version ran at most once and only if invoked.

### 3.7 Slash command (CMD)

#### `CMD-01`

When the user invokes `show`, the plugin shall display each chained signal's current value with the provider that supplied it (RES-02), the declared mode and its note when one is set, the current activity, a pending block with what it waits on (HOOK-03g), the API error a turn stopped on (HOOK-16), and how many background tasks a turn ended with (HOOK-02a). The two state axes carry no provider: one writer each means there is no tier to name (RES-06).

#### `CMD-02`

When the user invokes `set <field> <value>`, the plugin shall apply OVR-01 and re-render.

#### `CMD-03`

When the user invokes `clear <field>`, the plugin shall apply OVR-03 and re-render. When the user invokes `clear` with no field, the plugin shall apply OVR-04 and disengage the pane (BADGE-14) without re-rendering, since a render would engage it again.

#### `CMD-04`

When the user invokes `status <mode> [<note>]`, the plugin shall apply STATE-01 and re-render. `pause` / `retro` / `release` / `done` `[<note>]` are synonyms for `status <that mode> [<note>]` per STATE-07 / -08 / -11 / -09; `status dev` leaves whatever mode is set.

#### `CMD-05`

When the user invokes `resume`, the plugin shall apply STATE-06 and re-render.

#### `CMD-06`

When the user invokes `reset`, the plugin shall remove all per-session state and clear all render-adapter surfaces.

#### `CMD-07`

When the user invokes `render`, the plugin shall force a re-render with the current resolved state without changing any state.

#### `CMD-08`

When the user invokes `install [--dir <path>]`, the plugin shall perform the terminal-agnostic bootstrap steps (CLI wrapper on `$PATH` (in `<path>`, default `~/.local/bin`), tab completion, and removing a 2.x `statusLine` (STATUS-01)), then write the `beacon` dynamic profile (§6.6) and set Claude Code's program status reports to match the tab look (RENDER-06b), printing one line per step. While `tab.rich` is on (TITLE-08) it shall instead report whether those reports are on, writing nothing (RENDER-06c), and, when the installed iTerm2 is older than rich tabs need (NFR-13), warn with the installed version, the one required, and `config tab.rich off` as the way back, and carry on with the remaining steps. Every step is idempotent, so re-running `install` is the supported way to recover from drift. iTerm2 reloads its `DynamicProfiles` directory without a restart, so every *beacon-owned* step completes in place. It shall close by running the read-only layout audit (CLI-18), printing the table so each drifted setting and its reason are on screen, and then, when anything differs, invoking `configure --write` to apply them, which asks only whether to restart iTerm2 now or apply at the next quit (CLI-22). The app-wide Appearance settings are the one part of the recommended layout no dynamic profile can carry, so leaving them as advice left them drifted: the step read as *nothing left to do*, beneath a report saying otherwise. A non-zero exit from the write shall not fail the install, which shall then close by naming `layout --write` (CMD-28). When no terminal is reachable, which is the case for `/beacon:install-beacon`, the command the freshness nudge (HOOK-14) sends users to, the plugin shall invoke `configure --defer` (CLI-22) in place of the write, so the layout still converges after an update. While the tab style is the default, `install` shall also name `config tab.style compact` (CMD-32) as the way to switch. When no render adapter is applicable (iTerm2 absent: not macOS, or iTerm.app not installed), the plugin shall perform only the terminal-agnostic steps and point the user at the sessions view (`wip` / `watch` / `serve`). `install` shall not start the serve service (WIP-07), which is opt-in, but shall point the user at it. When the user has installed the service, `install` shall restart it once the wrapper is written, and print whether the restart succeeded: the process reads the script once at startup, so without the restart a new wrapper target never reaches the idle sweep (WIP-21) that paints parked tabs.

#### `CMD-08a`

When the user invokes `install --skip-layout`, the plugin shall run every step that lands in place and stop before the closing layout audit and write (CLI-18), closing instead by naming `layout` (CMD-28) as where that audit lives. The layout step is the one part of `install` that can quit iTerm2, and the app-wide Appearance prefs it settles say nothing about which copy of beacon the pinned surfaces reach, so a re-run whose whole purpose is to move those surfaces has no business asking to close every window.

That re-run is a **trial**: a working copy shall be runnable as the installed `beacon` for as long as one takes, so a change is dogfooded before it ships. `install` run from the checkout points the wrapper (CMD-13) and the `.zshrc` `source` line (§6.5) at it, both from the same `PLUGIN_ROOT`, and restarts an installed serve service so it runs the checkout too (CMD-08); running the highest installed build's own `install` points them back. A trial therefore uses the same install path a release does rather than a parallel one, and ending one lands exactly what a user has. `--version` is what says which is in force (CMD-30), and the freshness check already reads a target under a checkout as deliberate (HOOK-14).

#### `CMD-09`

When the user invokes `completions zsh`, the plugin shall install a tab-completion script such that `beacon <TAB>` works in a fresh zsh session. With `--print`, the plugin shall print the script to stdout instead of installing. Install location and `fpath` plumbing are implementation details (see §6.5).

#### `CMD-13`

The wrapper `install` writes (CMD-08) shall be an executable named `beacon` in `<path>` (default `~/.local/bin`) that execs the source script at `${PLUGIN_ROOT}/scripts/beacon`. The wrapper hardcodes its target path at install time and does not auto-refresh on plugin upgrade; drift is detected by the SessionStart freshness check (HOOK-14, Architecture Rule 11), which compares the path it reaches against the loaded plugin root. `install` shall also install zsh completions (CMD-09) so users never need a second command for tab completion to work. When the target directory is not on `$PATH`, the plugin shall print a warning.

The `install-cli` subcommand this requirement once named is **retired**. It ran exactly `install`'s first two steps, and it was the one the drift nudge pointed at, which made it the wrong answer to the situation it was reached for: the `.zshrc` `source` line is version-pinned the same way the wrapper is, and only `install` rewrites it, so refreshing the wrapper alone left the shell integration on the previous version. `--dir` moved to `install` (CMD-08); `completions` remains separately invocable (CMD-09) for a user who wants only that.

#### `CMD-14`

When the user invokes `copy-url`, the plugin shall copy the resolved `url` signal to the system clipboard. When invoked as `open-url [<dir>]`, the plugin shall open the project page for `<dir>` (default: the invoking cwd) per STATUS-08: the `web` button's configured `cmd` when set, else the web URL of `<dir>`'s `origin` remote opened in the default browser. Both resolve against a directory rather than reading persisted state, so they are correct from any shell and in any pane. `open-url` and `open-code` also back the status panel's two buttons (STATUS-08).

**CMD-16 (retired).** The branch-review subcommand (`beacon review`) and its `⇄ review` status-bar chip are removed in 2.0.

#### `CMD-15`

When the user invokes `json`, the plugin shall print the resolved state as a single JSON object on stdout, for consumers that need the full state without parsing the human-readable `show` output. The payload shall carry every resolved signal with the provider that supplied it (RES-02), both state axes, and the mode's note:

```json
{
  "project": "beacon",   "project_provider": "git-remote",
  "task": "split status into mode and activity",
  "task_provider": "override",
  "mode": { "name": "release", "note": "cutting v2.5" },
  "activity": "blocked",
  "branch": "split-status-into-mode-and-activity",
  "url": "https://github.com/chris-peterson/beacon/issues/38",
  "cwd": "~/src/github/chris-peterson/beacon",
  "claude_session": "9dfd2c69-…"
}
```

`task` is `null`, not `""`, when no provider returned one (RES-04), and `task_provider` is then `null` too. `mode` is a nested object because a mode and its note are one value with one writer (RES-07); a consumer cannot reach the note without the mode it annotates. WIP-01's session records carry it in the same shape, so the two payloads never disagree about a value they both describe. Neither state axis carries a provider key.

`task_provider` is the important half for a consumer rendering `task` and `branch` together: the branch name is the task chain's third tier (PROV-02), so the two keys are routinely byte-identical, and only the provider distinguishes a label the user or agent chose from a fallback worth suppressing.

**2.5.0 removed `status` and `description`** from this payload with no aliases. A `status` alias would have had to merge `mode` and `activity` back into one field, reproducing, for every consumer that read it, the exact defect RES-06 exists to remove.

#### `CMD-17`

When the `beacon` CLI is invoked with no subcommand, it shall print the usage text to stderr and exit non-zero. When invoked as `beacon --help` / `-h` / `help`, it shall print the usage text to stdout and exit zero.

**CMD-18 (retired).** The `/beacon:session-mode <mode> [<note>]` command is removed. It survived on one clause (that it stay model-invocable, so a skill owning a phase could enter the matching mode itself), and that caller never materialized: a skill runs `beacon release` in a single shell call, where a slash command spends a whole model turn reaching the same subcommand. The skills that actually drive mode transitions were written against the CLI from the start.

The collision it was built to resolve stays resolved, and more simply than before: `release` and `retro` are established verbs elsewhere in the surrounding tooling: a bare `/release` or `/retro` is ambiguous between beacon's mode setter and the skill of the same name, and beacon's convenience wrapper was the interloper. With no mode command at all, there is nothing left to collide. `pause` keeps a command of its own (CMD-25) because it is the one a *user* reaches for by hand.

**CMD-19, CMD-20, CMD-22 (retired).** The per-mode `/beacon:retro`, `/beacon:done`, and `/beacon:release` commands folded into CMD-18, which is itself now retired; the modes are reached through the CLI.

#### `CMD-21`

When the user invokes `data-dir`, the plugin shall print the resolved `<DATA_DIR>` path on stdout. This is an internal contract for locating the per-pane cache files from a context that gets no `${CLAUDE_PLUGIN_DATA}`. The shell integration reads the same value through `shell-init` (CMD-27), which answers it alongside the rest of its source-time state in one process.

#### `CMD-23`

When the user invokes `refresh-iterm-profiles`, the plugin shall re-render the `beacon` dynamic profile (§6.6) from the template and the current user config, and nothing else: no wrapper, no completions, no shell integration, no app-wide layout advisory. This is the apply path for a setting the profile carries (RENDER-06): iTerm2 reloads the `DynamicProfiles` directory on change, so the re-render reaches every open pane without a restart. Off iTerm2 the subcommand shall exit non-zero saying so, rather than writing a profile nothing will load.

A re-render cannot reach a profile iTerm2 holds a saved copy of (DIAG-05), so where the render finds one the plugin shall report it and exit non-zero, naming `--remigrate`. Given `--remigrate` it shall invoke the CLI's migration re-arm (CLI-19) instead, inheriting its stdio so the restart is confirmed on the tty, and exit with its status. The flag is opt-in because the restart closes every window and pane, the one thing this subcommand does beyond the re-render, and the user's to ask for.

That reload is the assumption the whole subcommand rests on, so it shall be checked rather than assumed: after a successful render the plugin shall report any profile iTerm2 has stopped loading (DIAG-05) and exit non-zero naming the remedy, `--remigrate`, as above. A render that writes its file and reports it written, while iTerm2 reads none of it, is the failure mode this closes: nothing in the command's own output distinguishes it from success. `install` (CMD-08) makes the same report at its profile step, which is where an iTerm2 upgrade is most likely to be met.

The upgrade path is CMD-26, not this subcommand. What it *is* for is the staleness a version bump can't explain: a setting the profile carries changed in the user config (RENDER-06, the only one a user initiates), and reclaiming a profile edited in iTerm2's GUI, which is also why the render never short-circuits on matching content, since iTerm2 re-serializes dynamic profiles back to disk with such edits folded in.

It is never a first-install step: `install` (CMD-08) writes the profile itself, through the same renderer, so a fresh install has it already and this subcommand only ever re-applies. It keeps a separate subcommand rather than folding into `install` because it fully does its own job (a setting the profile carries reaches a pane only through it) and because its footprint is `DynamicProfiles/` alone, where `install` also rewrites `.zshrc` and the `$PATH` wrapper to whatever root it ran from. It is deliberately not named `install-*`: that prefix means the bootstrap (CMD-08, CMD-26).

#### `CMD-24`

When the user invokes `drop <ref>`, the plugin shall remove the matching deliverable from the session's row (STATUS-03) and record its URL in `deliverables.dropped` so acquisition does not re-record it. `<ref>` matches an entry's stored ref (`#42`), its rendered form (`otherproj#9`, what the row put in front of the user), or its URL. When nothing matches, the plugin shall say so on stderr and exit non-zero.

When the dropped URL is the one `announced.cr` holds (PROV-07 tier 0), the plugin shall also clear `announced.cr`, and clear `resolved.url` / `resolved.url_label` where `resolved.url` is that URL, so the next publish re-resolves the link through PROV-07's other tiers. `<ref>` given as that URL matches even with no row entry left. The match is on the URL alone: a drop naming any other deliverable leaves the announcement and the resolved link as they are. One announcement lands in the announced field, the resolved link, and the row, and the link segment (STATUS-02) renders the resolved URL whenever the row is empty, so a drop that reached the row alone would leave the footer linking the CR the user just removed until a new session. beacon cannot tell a misread announcement (a documented example quoted at the start of a line) from a real one, so the user's drop is what decides.

Acquisition cannot tell a deliverable the session is working from one it merely crossed (a URL pasted as a reference is indistinguishable from one being worked), and the list is capped, so noise left in place evicts real work. The removal has to be remembered rather than merely applied: the bound route is re-read on every publish, and a forgotten drop would put the entry back on the next turn. Both the list and the drop record are session-scoped and cleared by the fresh-start wipe (HOOK-08a).

Whether recording should be gated behind config (an opt-out for sessions that cross many references) is deliberately left open; the intent is on by default, and living with it answers the question better than guessing at it.

#### `CMD-25`

The plugin shall provide a `/beacon:pause [<note>]` slash command that parks the session: a thin shim onto the CLI's `pause` subcommand (CMD-04 / STATE-07), carrying no behavior of its own. It shall instruct the model to do no reasoning beyond running the command and confirming in one line; the tab's glyph is immediate because the CLI renders synchronously, and the status panel's ribbon (STATUS-09) follows at the turn's end, when the panel reads again.

`pause` is the only mode with a command because it is the only one a *user* reaches for by hand, mid-session, on the way out of the chair. The rest are entered by a skill that owns a phase (a release flow, a retro, a stand-down), and a skill reaches the CLI directly in one shell call. So the command shall be **user-invocable only**: a model-facing door here would duplicate `beacon pause` at the cost of a model turn.

It shall **not** pin a `model:` override. A cheaper model runs on a different model than the session, whose prompt cache cannot be reused, forcing a cold prefill of the entire initial context, slower than the one-line reply costs on the session model. The latency of a slash command is prefill, not generation, so keeping the turn on the session model (warm cache) is what makes it fast. For a truly instant, no-model-turn park, `beacon pause` is the path.

#### `CMD-26`

The plugin shall provide a `/beacon:install-beacon [--dir <path>]` slash command that runs `install` (CMD-08) from `${CLAUDE_PLUGIN_ROOT}`, and shall be **user-invocable only**. It exists because it is the only door to the *newly installed* plugin root: the wrapper on `$PATH` and the `.zshrc` `source` line both hardcode a version-pinned path, so `beacon install` run through a stale wrapper re-points both at the version it already names. The SessionStart freshness hook (Architecture Rule 11) names this command for that reason, and says so.

The name carries the plugin rather than reading `/beacon:install` because a bare, un-namespaced `/install` is what the user actually types, and every sibling plugin with a `$PATH` wrapper needs the same door; four of them collide on that one word. `install-<plugin>` is unique bare, and unlike `install-<plugin>-cli` it neither stutters against the namespace nor claims the step is CLI-only, which for beacon it is not (CMD-08 writes the status line, the shell source line, and the dynamic profiles too).

#### `CMD-27`

When the user invokes `shell-init`, the plugin shall print the source-time values `shell/beacon.zsh` needs as a shell-quoted, zsh-sourceable block on stdout: the state directory under `<DATA_DIR>` (§6.2), the modes STATE-04 leaves on the next command, the ribbon's text color, and each mode's glyph, label, and ribbon band from `MODE_SPECS`, with the look a writer other than the user gets (STATE-16) keyed by that writer.

Asking python costs an interpreter startup in every new terminal, so the shell caches the block on disk and regenerates it only when the plugin script is newer than the cache, and the steady state spawns nothing. The cache is keyed by plugin root, so a marketplace install and a working tree each keep their own block, built from their own script. Nothing in the block reads the user config, so the script is the cache's only input.

#### `CMD-28`

When the user invokes `layout [--write] [--yes] [--keys <csv>]`, the plugin shall run the CLI's layout audit (CLI-18) with those flags, passing its stdio through (`--write` confirms each setting on the tty), and exit with its status, so the audit's non-zero drift exit is the plugin's too. Off iTerm2 the subcommand shall exit non-zero saying so.

`beacon` is the only interface a user is expected to type. `beacon-iterm` is how beacon reaches iTerm2 (D2) and is invocable on its own for CI and ad-hoc scripts, but a user who reaches for the layout settings should not have to learn that a second executable exists; the one who does typically arrives from `install`'s closing audit, having already typed `beacon`. So the plugin fronts the verb and tells the CLI which name to advertise (`BEACON_LAYOUT_COMMAND`), and every user-facing surface (the audit's advice, `install`'s drift line, the docs) names `beacon layout`.

It is a separate verb from `refresh-iterm-profiles` (CMD-23) because the two write disjoint things and only one needs a restart: `layout` covers app-wide Appearance preferences no dynamic profile can carry, while `refresh-iterm-profiles` re-renders beacon's own profiles, which iTerm2 reloads live. CMD-23's exclusion of an app-wide layout advisory stands: the layout has its own door rather than a mention inside another command's output.

#### `CMD-29`

When the user invokes `doctor [--since <when>] [--json]`, the plugin shall apply DIAG-05, DIAG-06, and DIAG-07. `--since` accepts the same duration-or-timestamp form as `wip` (WIP-03) and defaults to 7d.

#### `CMD-30`

When the user invokes `--version` (or its alias `-v`), the plugin shall print its manifest version, suffixed `-dev.g<short-sha>` where this copy is a working tree rather than an installed plugin, and shall append `.dirty` where the tree differs from that commit. Both copies otherwise report the same manifest version, so nothing distinguishes an unreleased beacon from the released one of the same number, which is the question `--version` is asked to settle. Where the sha cannot be read the suffix shall remain `-dev`: the marker is the answer, the ref is the detail.

The ref is a semver **prerelease** identifier, not `+build` metadata: build metadata is ignored for precedence by every comparer that follows the spec, so a dev build carrying it compares equal to the release it shadows. The `g` prefix (git-describe's own, for the sha that follows) is what keeps the identifier valid, since a short sha of all digits would read as a numeric identifier, which may not carry leading zeros. tack ([CLI-29b]) and git-fi (`BUILD-02`) report the same shape, so one reading answers all three.

#### `CMD-31`

The plugin shall accept `task <value>` and `project <value>` as top-level subcommands, each equivalent to the corresponding `set` invocation (CMD-02). These two fields are what a session relabels while it works, and they are typed from an ambient rule on almost every session, so they carry a shorthand the other override fields do not.

#### `CMD-32`

When the user invokes `config`, the plugin shall print the user config file's path and the effective value of each setting it manages: rich tabs (TITLE-08), listed first among the tab settings, the tab style (TAB-04), the tab look (TAB-05), the tab indents (TITLE-06a), the tab-label font size (CLI-18a), the tab's vertical padding (CLI-18b), the per-pane title bars (CLI-18c), iTerm2's own notifications (RENDER-06), the auto-pause window (STATE-16), the allowed browser origins (WIP-18), the built-in ones included, and the stack order (STATUS-03). Every tab setting lives in one `tab` object in the user config, and its `config` name is the dotted path to it. `config tab [reset]` shall print every tab setting, or remove the `tab` object so each reads as its default and offer the layout restart; a `tab` that is not an object shall be recorded to the error log (`config.tab`) and read as no settings. When rich tabs were on, `config tab reset` shall also re-render the profile as `config tab.rich` does, since the reset turns them off. `config tab.rich [on | off | reset]` shall print `on` or `off`, or set `tab.rich` to `true` or `false`, or remove it so the default (`off`) applies; then re-render the profile (CMD-23), which cascades the setting to iTerm2's own `Show Rich Tab Content` (§6.6), say that open shells pick it up on `exec zsh` and, when turning it on, that only windows opened in the `beacon` profile draw the lines, warn when the installed iTerm2 is too old (NFR-13), and offer the layout restart, whose layout it changes (CLI-18d); a value that is not a boolean shall be recorded to the error log (`config.tab.rich`) and read as `off`. `config tab.style [minimal|compact|regular]` shall print the tab style, or set `tab.style` and offer the layout restart, which switches iTerm2's theme to match (CMD-28). `config tab.look [modern|legacy]` shall print the tab look (TAB-05), or set `tab.look`, bring Claude Code's status setting in line with it (RENDER-06b), and say that running sessions switch over when restarted; a malformed `tab.look` shall be recorded to the error log (`config.tab.look`) and read as `modern`. `config tab.indent.1 [<spaces> | reset]` and `config tab.indent.2` shall print that line's indent (TITLE-06a), or set its entry in `tab.indent`, or remove the entry so the style's default applies; `config tab.indent [reset]` shall print both, or remove both. `config tab.font-size [<points> | reset]` shall print the tab-label font size (CLI-18a), or set `tab.font_size` (10 to 30), or remove it so the default applies, and offer the layout restart, which applies it with the height that follows it; a malformed `tab.font_size` shall be recorded to the error log (`config.tab.font_size`) and read as the default. `config tab.vertical-padding [<points> | reset]` shall do the same for `tab.vertical_padding` (CLI-18b, 0 to 20), logging a malformed value as `config.tab.vertical_padding`. `config pane-title-bar [on | off | reset]` shall print `on` or `off` (CLI-18c), or set the top-level `pane_title_bar` to `true` or `false`, or remove it so the default (`off`) applies, and offer the layout restart; it sits outside `tab` because it governs panes, and a value that is not a boolean shall be recorded to the error log (`config.pane_title_bar`) and read as `off`. To **offer the layout restart**, the plugin shall run the layout audit (CLI-18) with the settings as they now stand and, when nothing differs, print nothing more. When a setting differs, iTerm2 is running, and a terminal is reachable, it shall ask `NOTE: this requires restarting iTerm2, do that now? [y/N]` and, on yes, run `configure --write --yes`; on no, on Enter, with iTerm2 closed, or with no terminal to ask on, it shall run `configure --defer` (CLI-22). Either write covers every drifted setting, not only the one just changed, since the layout converges as a whole. Reading a setting, or a refused value, offers nothing. Rationale: the restart is the only decision applying these involves, and naming `layout --write` for the user to type left a value saved but not shown whenever they skipped it. `config iterm-notifications [on | off | reset]` shall print `on`, `off`, or `profile` (RENDER-06), or set the top-level `iterm_notifications` to `true` or `false`, or remove it so the parent profile decides, and then re-render the profiles (CMD-23) so it applies to every open pane without a restart; a value that is not a boolean shall be recorded to the error log (`config.iterm_notifications`) and read as unset. Setting a tab value leaves the other tab settings in place, and removing the last one removes the `tab` object. `config auto-pause [<duration> | off]` shall print the auto-pause window (STATE-16), or set `auto_pause`, or remove it, which turns auto-pause off. Setting a window shall then check that a `beacon serve` answers on its loopback port and, when none does, say that auto-pause runs in it and name `serve install` (WIP-07). `config origins [add|remove <origin>]` shall list the allowed origins, or add one to `focus_origins` or remove one from it, and say that `serve` reads them at startup. `config stack-order [merge | top | toggle | reset]` shall print the order the status lines draw a tree in (STATUS-03 *Order*), or set the top-level `stack_order`, `toggle` setting the other order and `merge` or `reset` removing the key so the default applies; the status panel's order toggle (STATUS-06) runs `toggle`, and every panel draws the new order on its next read.

An origin shall be stored in the form a browser sends it (`scheme://host[:port]`, lowercased, no trailing slash). A value with a path shall be refused, because it could never match an `Origin` header, and a built-in origin cannot be removed. Every write shall keep the config's other keys, and a config file that does not parse as a JSON object shall be left untouched with an error naming it. Rationale: both settings are ones a user reaches for more than once (switching tab style while trying the two, adding a dashboard host), and hand-editing the JSON is where a stray comma silently reverts every setting to its default (`_load_config` reads a malformed file as empty).

#### `CMD-33`

When a caller invokes `block <target>`, with an optional `--skill <name>`, the plugin shall record a **review** held on the session: the target (a path, or a change request's URL), the skill when given, and the time, and render. When it invokes `unblock`, the plugin shall drop the record and render; an `unblock` with none held does nothing else. While a review is held, the block's `kind` is `review` unless a hook has recorded a kind of its own (HOOK-03g), the color state is `blocked` (BADGE-09a), the tab leads with `👀` (TITLE-06), and the status line names the target (STATUS-04). anchor's announcements hold and release the same record (HOOK-17). Apart from reading that release, the tool and prompt hooks shall leave it alone; a Stop whose payload lists no running background task (HOOK-02a) shall drop it, and so shall a fresh start (HOOK-08a), disengagement (BADGE-14), and the age sweep (WIP-06). A record that does not parse, or carries no target, shall be recorded to the error log (`state.review`) and read as none held.

Rationale: some tools wait on the user somewhere no hook can see. anchor's review viewer opens in a pane of its own and is read back after the turn has ended, so the session reads `background` (HOOK-02a) for the whole span, the same as a build it is waiting on. Only the caller knows when the review opens and closes, so it states both. The hooks' clears (HOOK-03b) are right for a prompt, which any next tool call or turn boundary resolves, and wrong here: every one of them fires while a viewer is open. A review is shown by something still running, though, so a turn that ends with nothing running has no review open, which is what ends one requested and never launched. beacon picks the glyph from the kind rather than taking one from the caller, so no caller can put a mark on the tab that means something only to itself.

#### `CMD-34`

When the user invokes `link set <label> <url> [--emoji <emoji>]`, the plugin shall record a link of the session's own, which the status panel draws (STATUS-11). The emoji shall be a field apart from the label, `🔗` when none is given. Setting a label already there shall change its URL and keep its place, and its emoji unless a new one is given. `link clear <label>` shall remove that link, saying so on stderr and exiting non-zero when there is none by that label; `link clear` shall remove them all; and `link` alone shall print each emoji, label, and URL, one link a line. A session shall hold at most four. A fifth, a label that is empty or longer than 24 characters, a URL that is not `http` or `https`, and an `--emoji` that is text, or longer than 8 code points, shall each be refused with a message naming the limit, leaving what is recorded as it was. Control characters shall be stripped from all three, as from an announced value (PROV-07).

The links belong to one session: they are per-session state, read from no user config, and a fresh start clears them (HOOK-08a). `clear` and `resume` leave them, since a link is neither an override nor a mode.

Rationale: the page worth a link differs by session, so a user-wide setting would put the day's tracker on every pane. The panel's head row is one line shared with the branch, which never wraps, so the limits keep the links from squeezing it out. They refuse rather than trim because the label is what `clear` takes, and a shortened URL opens a different page. The emoji is its own field because the label is what the user types to change or clear a link, and an emoji inside it is hard to type.

---

### 3.8 Cross-session introspection / export (WIP)

`wip`, `watch`, and `serve` read across **all** sessions' state, not just the current pane. `wip` and `serve` emit a machine-readable snapshot of active work streams; `watch` renders the same snapshot as a live, person-facing view. They are read-only: unlike every other plugin command they invoke no render adapter and paint no surface (the §4.1 pane anatomy is unchanged). Because they need no adapter, they are the surface beacon offers in **any** terminal: the sessions view a user on a non-iTerm2 terminal relies on. Their purpose is to surface "what is actually being worked on right now" with higher signal than a planned-work tracker alone can give, feeding external dashboards (e.g. the goals "wip" tab) or, for `watch`, a person scanning their own panes.

The state-file directory (§6.2) is the single source of record. Every consumer reads it: the per-pane adapter resolves the current session's fields, the sessions view's commands enumerate all sessions, and `serve` re-reads on every request (WIP-04); it holds no state of its own. So the sessions view and the per-pane adapter cannot disagree: they project the same files.

#### `WIP-01`

When the user invokes `wip`, the plugin shall enumerate every session with state on disk, resolve each from its stored fields (`mode` with its note, `activity`, `planning`, task, anchored project/cwd, last-activity, Claude session id), and emit one record per session. Each record carries **every** state axis plus the `color_state` a tab in that state would be painted, so the sessions view and the tab strip agree without a consumer re-deriving the mapping. `mode` is the nested `{name, note, glyph, stood_down, inactive}` tuple, byte-identical in shape to CMD-15's: beacon's two published payloads describe the same value the same way, and a consumer reading both writes one accessor. `glyph`, `stood_down` (STATE-15, which the sessions view's status order sinks below the work in flight, WIP-10), and `inactive` (the sweep's park, STATE-16) ride with the name so a consumer keeps no copy of `MODE_SPECS`. RES-07's ownership is what makes it nested rather than two sibling keys: a flat top-level `note` is precisely the shape that let the old `description` drift into claiming to be session-level recall context. With `--json` the plugin shall emit a single object `{ generated_at, window_since, sessions[] }`; otherwise a human-readable table grouped by correlated route. Each record carries both the Claude session id (`session`) and beacon's per-pane hash, plus a `focusable` boolean (FOCUS-03), what a pending block waits on (`kind`, HOOK-03g, or `review` while a caller holds one, CMD-33; null when nothing is pending or the kind is unknown), the held review as `{target, skill}` (`review`, CMD-33; null when none is held), the API error a turn stopped on (`stop_error`, HOOK-16; null unless the activity is `error`), how many background tasks a turn ended with (`background`, HOOK-02a; null unless the activity is `background`), the resolved `task` (PROV-02, read from the last-rendered snapshot, since task is not anchored like project; this is also what supplies the identity stability that the retired pause-time freeze, STATE-03, used to pin into overrides), an `icon` reference (PROV-08, WIP-08; null when the project ships no icon), the bound tacks (`tacks`, WIP-09; the route-scoped tacks the session is driving, empty when none is recorded), and the most recent conversation turn (`latest_turn`, WIP-11; null when none is recorded). When two state buckets carry the same Claude session id (a session that moved panes, e.g. `claude --resume` in a new pane, leaves its prior pane's bucket behind), the plugin shall emit only the most recently active bucket's record; buckets with no session id are distinct panes and are never collapsed. Resolution uses stored fields only: the anchored project/cwd (HOOK-08) under any `project` override (OVR-01), which is the order the render chain reads them in, so the snapshot does not depend on any pane's current subprocess cwd and a pinned label reads the same on the row as on the tab. A session that carries only a session id with no project/cwd anchor is omitted; it carries no work-stream signal.

#### `WIP-02`

The plugin shall resolve a session's route solely from the **tack announced** when it bound the session (`codes.bridgeai.tack/session.started`), recorded as `announced.route` by the same PostToolUse handler that reads anchor's announcements, and shall infer it from nothing else. A session tack never bound has no route, and no tacks. Nothing is inferred: the project's name, the branch, and a `.tack` pin file in the anchor cwd all say where a session *is*, never which route it is *working*, and every one of them guessed wrong on a route whose slug differs from all three.

The record carries the Claude session id it was announced for, and one naming a different session is discarded. State keys on the pane, which outlives any single Claude session, so this is what keeps a fresh `claude` in a reused pane off the last tenant's route. It is a stamp rather than a HOOK-08a wipe because tack announces a binding once per session id: wiping would strand a session that kept its id across the boundary with no route and nothing left to re-announce one, where the stamp reads correctly whichever way the id goes.

What is currently *true* of that route (its group, and each tack's summary, status, and references), the plugin shall read from tack's CLI (`tack tree <slug> --json`), memoized per route for the life of the process. Those attributes are mutable after the binding fires, so an announcement could only carry a snapshot that goes stale; and an announcement is the producer's own shape, which a consumer has standing to depend on but not to design. Neither half reads tack's storage: the route files are a schema tack is free to change with nothing to catch it, where the CLI grammar is recorded and published. The route resolves to its slug alone when the CLI cannot serve it (renamed, removed, or tack uninstalled since): the name stands, its content is not invented. Correlation is best-effort and shall never fail the command.

#### `WIP-03`

`wip` shall window by session last-activity (the newest mtime across a session's state files). With no flag it shall default to a trailing window (the bare command shows recent work, not the full history); `--since <ISO-8601>` shall set an explicit start; `--all` shall disable the window. The intended explicit window is "since the prior dashboard refresh", so the snapshot shows what has been active since the user last looked; the order within it is WIP-10's. Sessions in a declared mode are exempt from the window: a mode is deliberate and stays relevant however long it sits, so it survives past the cutoff where a dev-cycle session of the same age would be dropped. The exemption is gated on the mode so that it follows the declaration, not the activity, which is what the merged field made ambiguous.

#### `WIP-04`

When the user invokes `serve [run] [--port <n>]` (`run` is the default action, so the bare verb runs in the foreground), the plugin shall serve the `wip --json` payload over HTTP on `127.0.0.1` (default port 8787) at `GET /wip.json`, honoring optional `?since=` / `?all=` queries, under the WIP-18 access model. At `GET /` (and `/index.html`) it shall serve the bundled reference dashboard (WIP-10). The server binds loopback only; beyond the read-only `GET /` and `GET /wip.json` it exposes the mutating `POST /focus` (FOCUS-01) and `POST /forget` (FORGET-01) actions, which add FOCUS-04's body drain to the access model every route shares. This enables near-realtime polling when the dashboard is opened locally; a deployed dashboard that cannot reach loopback falls back to a snapshot baked at refresh time. The same `serve` verb's `install` / `uninstall` / `status` actions manage the always-on supervised unit (WIP-07).

#### `WIP-18`

Every route `serve` exposes shall be reachable only from the loopback bind and an allowed browser origin: the reads (`GET /`, `/wip.json`, `/icon/<hash>`, `/turn/<hash>`, `/panel/<hash>`) exactly as much as the mutating `POST /focus` (FOCUS-04), `POST /forget` (FORGET-03), and `POST /open` (WIP-23). A request whose `Host` header does not name the loopback endpoint (DNS-rebind defense), or whose `Origin` is neither a loopback origin nor on the dashboard allowlist, shall be rejected. A response shall carry `Access-Control-Allow-Origin` only when the request's own `Origin` passed that check, echoed back verbatim and paired with `Vary: Origin`; a request that sends no `Origin` (curl, a same-origin fetch) is served without the header, which is the only header a browser consults. A *present* `Origin: null` is a foreign origin, not that case: a browser sends the literal `null` for every opaque origin (a sandboxed iframe, a `data:` URL, a cross-origin redirect), and any page can create one on demand. The allowlist shall be the built-in public dashboard origin plus the `focus_origins` list in the user config file (`$XDG_CONFIG_HOME/beacon/config.json`, default `~/.config/beacon/config.json`), so a deployment on a private host extends the allowlist without committing its origin to the source; the config is read at serve startup, and an absent or malformed file degrades to the built-in allowlist rather than failing.

Rationale: the read payload carries `latest_turn` and `/turn/<hash>` serves `latest_turn_full` (WIP-11, WIP-14), both transcript-derived (the user's own prompts and the agent's replies, across every session on the machine), and the always-on unit (WIP-07) keeps the listener up whether or not a dashboard is open. A wildcard read path hands that to any page the user's browser happens to have loaded. A remotely-hosted dashboard reaches the feed by declaring its origin, which is a choice the user makes once, rather than by the service defaulting open.

#### `WIP-18a`

A request WIP-18 refuses shall be recorded to the error log, as `serve.origin` with the `Origin` that asked or `serve.host` with the name it claimed, and `doctor` shall answer each with the advice that resolves it: for an origin, adding it to `focus_origins` in the user config file and restarting the service. Each distinct value shall be recorded once per `serve` process, and the number of distinct values one process records shall be bounded. Rationale: the refusal is answered with a `403` and nothing else, so a dashboard whose origin the config omits reads as a dead feed in the browser and as a clean install in `doctor`, and the browser console is the only place the cause appears. Recording it per request instead would let a dashboard polling every few seconds push every other error out of the log, and let a caller varying its `Origin` do so deliberately.

#### `WIP-18b`

When a browser sends a CORS preflight (`OPTIONS`) for a mutating route, `serve` shall answer it under the same access model as the request it precedes (WIP-18), naming the methods and headers that request may carry. A preflight is the browser asking permission on the page's behalf, so refusing it refuses the request; answering it more permissively than the request itself would hand a foreign page a yes the request would then have to take back.

#### `WIP-05`

A `--since` value shall accept either a relative duration (`90s`, `30m`, `2h`, `1d`, `1w`: that long before now) or an ISO-8601 timestamp.

#### `WIP-06`

When the user invokes `prune [--since <when>]` (alias `--keep`), the plugin shall keep sessions active within that window and remove all per-session state for the rest (default 30 days; same duration/ISO grammar as `wip --since`), always keeping the current session. This is garbage collection for accumulated pane state, including project-less sessions that never reached SessionStart; a pruned session repaints on its next hook event.

The same sweep, at the same default retention, shall also run unprompted at `SessionStart`, throttled to at most once a day by a stamp file's mtime and failing no hook (NFR-06). Rationale: as a verb alone it went unrun, so a long-lived install accumulated state for every pane it had ever opened (`latest_turn` and `latest_turn_full` among it, WIP-11, WIP-14), held indefinitely past the window any sessions-view consumer reads. Retention that depends on the user remembering to invoke it is not retention. The throttle is what keeps a burst of `claude` launches from each paying for a full scan.

The same sweep shall also collect the **per-pane cache files** (the engagement markers (`engaged-<pane-guid>`) of §6.5, and the `cwd-<pane-guid>.txt` and `url-<pane-guid>.txt` handoff files the status bar's buttons read (§4.4, retired in 3.0 and 2.0), which no writer creates but every pane running an earlier version left behind) for panes idle beyond the same cutoff, keeping the current pane's. The collected filename shapes are enumerated rather than inferred, since the cache directory also holds files that are not per-pane. These are keyed by pane GUID while state is keyed by the session hash, which is a one-way SHA-1 of that GUID (§6.4): a pruned session's cache files are therefore not derivable from its state files, so the cache sweep goes by each file's own mtime. Both writers rewrite on every prompt or re-touch on every hook, so mtime tracks pane activity the same way the state sweep's own recency probe does. Without this the cache is unbounded: a file per pane ever opened, outliving the state that named it.

#### `WIP-08`

A record's `icon` field (PROV-08) shall carry a URL the dashboard can load, or null. When the icon is an `http(s)` override, the field shall be that URL directly, so an online icon loads from any dashboard origin. When the icon is a local file (an override path, or the discovered project icon), the field shall be the reference `/icon/<hash>`, and `serve` shall stream that file's bytes at `GET /icon/<hash>` on the same loopback bind as `GET /wip.json` (WIP-04), under the same WIP-18 access model, with a content type chosen by extension. The route serves only beacon's own anchored/override path for the requested hash (the request carries the hash, never a path) and shall refuse any resolved path whose extension is not an allowed image type, so the loopback route cannot be steered into serving arbitrary files. Local-file icons therefore require the live loopback endpoint the near-realtime feed already uses; a dashboard reachable only by the baked snapshot still renders online (`http`) icons.

#### `WIP-10`

The plugin shall bundle a self-contained reference dashboard (`dashboard/index.html`: inline CSS/JS, no build step, no external dependencies) and `serve` shall serve it at `GET /` (WIP-04). It shall poll `GET /wip.json` from its own loopback origin, render one card per session (project, task, mode with its glyph and note, activity color state, latest turn, branch, route, last-activity age; the latest turn ellipsized to a single line per WIP-11), in one list with no section headings, in the status order or recency as a switch in its top line shows. The **status order** is computed, not chosen: the sessions waiting on the user (a prompt open, a turn stopped on an error, a review held, or the attention marker set, read off the axes rather than `color_state`, since a planning session spends that color on the permission axis), then those working, then the idle (a turn that ended with background tasks still running among them, as its gray dot says), then the parked and finished (a mode that is `stood_down`, STATE-15), each rank newest first. **Recency** is newest first, whatever the state. The switch shows `sort` with both orders named and the one in force lit, so it reads as how the list is sorted rather than as what a click would do. A click on the other order switches to it, and the browser remembers the choice. In the status order the parked and finished shall sit below a rule, on a ground darker than the panel's, their names unweighted and their mode's hue an edge rather than a tint; recency mixes them in by age. A session waiting on the user glows (`needs-you`) and is never tucked into a project stack (WIP-15), so it is never hidden behind another. Each card shall also surface the session's bound-tack references (WIP-09) as links, emphasized in order: change requests, then issues, then other. Clicking a card shall expand it to reveal the full turn (fetched on demand per WIP-14) and further detail (cwd, capture time, session hash); a dedicated per-card control shall focus the session (FOCUS-01) and another shall dismiss it (FORGET-01), both reaching the same loopback routes, so the served dashboard satisfies the FOCUS-04 / FORGET-03 access model without extra config. A non-focusable session (`focusable: false`, FOCUS-03) shall show no focus control. The dashboard is a starting point a user can clone and restyle, or replace with their own consumer of the same `/wip.json` + `/panel` + `/focus` + `/forget` + `/open` contract (WIP-22, WIP-23); the sessions view requires no iTerm2 or macOS, so the dashboard works in any browser regardless of the session's terminal.

#### `WIP-07`

The serve service is opt-in: the user enables it explicitly, and `install` does not (CMD-08). When the user invokes `serve <install|uninstall|status>` (the lifecycle actions of the same `serve` verb whose bare form runs in the foreground, WIP-04), the plugin shall manage a platform-native supervised process that keeps `serve` always running, so an external dashboard has a stable endpoint to poll. `serve install` shall write, load, and start a launchd user agent (macOS) or systemd user unit (Linux) that restarts the process on failure, and shall report success only once `serve` answers on its loopback port, naming the error log when it doesn't. The launchd agent is started explicitly (`kickstart`) because launchd can load a `RunAtLoad` agent and defer its spawn. `serve uninstall` shall unload and remove it; `serve status` shall report whether the unit is installed, whether its process is running (with the pid under launchd), and whether the port answers. On a platform with no supported supervisor, the command shall print the manual `serve` invocation rather than fail. The unit shall invoke the stable CLI wrapper (`~/.local/bin/beacon`, CMD-13), not a version-pinned path, so a plugin upgrade that refreshes the wrapper keeps the service working without rewriting the unit; `install` restarts the service so the running process picks up the new target (CMD-08). The service changes no contract: the state files remain the source of record and the server stays a stateless projection (WIP-04); the per-pane render path (§4) is never routed through it.

#### `WIP-21`

While `serve` runs, it shall run the **idle sweep** once a minute: enumerate the recorded sessions, park each that STATE-16 selects, move each earlier park's note on to its current bucket (STATE-16), and render each session it parks or relabels to its own pane through the terminal that session recorded (HOOK-15, CLI-21), with the session name set through Apple Events as the hooks set it (TITLE-04). A session's age is the newest mtime among its state files, the measure the activity window already uses (WIP-03); the sweep's own writes make a parked session look fresh, which is harmless because STATE-16 skips paused sessions and a relabel reads the time stored with the park.

The sweep shall fail no request and never stop `serve`: an error parking or rendering one session is recorded to the error log (as `serve.park`) and the sweep moves on to the next.

Rationale: a parked session is one where no hook fires, so parking can't ride a hook. `serve` is the one beacon process that outlives any session, and it already enumerates every session for `/wip.json`. Keeping the sweep there means a user who never installs the service (WIP-07) loses only this behavior, and nothing they have today.

#### `WIP-09`

When tack's announcement named the tack(s) a session is driving (one on `session.started`, the full touch-ordered list on `session.ended`), each `wip` record shall carry a `tacks` array: the bound tacks in touch order (the last is the session's current focus), each as `{ id: "<slug>/<tack-id>", tack_id, summary, status, kind, refs }`. Tack IDs are route-scoped, so `id` is qualified with the route slug (the cross-route address tack itself uses for `tack tree` / `tack move`). `kind` is `existing` when the tack carries a deliverable or a forge PR/MR/issue link, else `emerging`, derived from the tack's own state rather than stored, so a sessions view can distinguish work resumed on a tracked tack from work spun up fresh in the session. `refs` is the tack's reference URLs (its deliverable and links) each classified `{ type, url }` where `type` is `cr` (a GitHub pull request / GitLab merge request), `issue`, or `other`, the emphasis order a consumer surfaces them in (change requests first). The array is empty on a route-level binding (`session.started` carries no tack when the prompt hook binds the route before the work has one) and when the route document holds no tack by that id (removed since). `summary`, `status`, `kind` and `refs` come from the route document rather than from the announcement, so a tack that gained a deliverable after the binding reads as `existing` with nothing needing to re-announce it.

#### `WIP-11`

Each `wip` record shall carry a `latest_turn` object (the session's most recent conversation turn), or null when none is recorded. The object is `{ role, text, at }`: `role` is `human` (the user's prompt) or `agent` (Claude's reply); `text` is a single-line excerpt of that turn; `at` is its ISO-8601 capture time. The plugin shall derive it from observable events with no agent cooperation: at `UserPromptSubmit` from the submitted prompt, at `Stop` from the trailing text of the session's last assistant message (HOOK-03c reads the same transcript). It shall be written at hook time and persisted as per-session state, so the cross-session scan (WIP-01) reads a stored value and never opens a transcript. `text` is the turn's first non-empty line with leading markdown markers removed and whitespace collapsed, capped only to bound the payload; the *display* truncation (the trailing ellipsis, placed at the consumer's available width) belongs to the consumer (WIP-10), not to this stored value. A turn that yields no text (e.g. a pure tool-use turn at `Stop`) leaves the prior value in place rather than blanking it; a fresh-start wipe (HOOK-08a) clears it. Rationale: `task` (PROV-02) is the curated headline a session sets when its focus shifts and is only as current as that cooperation; `latest_turn` is the always-on play-by-play that fills the gap, so a session that never labels itself still carries signal in the sessions view.

#### `WIP-12`

Every sessions-view consumer shall show **every** axis it has a value for, because a session blocked on the user is blocked whatever mode it declared and whatever it is permitted to do, and the merged field could surface only one of them, always the mode.

The split follows the tab's (§4.1): the color dot carries `color_state` (activity), and the mode carries its own glyph: the same `MODE_SPECS` mark the tab shows, so a row and its tab read identically. The text-only consumers (`wip`, `watch`) render the state column as every axis with something to say, joined by `·` (`plan·release·blocked` at its fullest, the bare activity when nothing else is declared), with the mode's note on a plain `—` lead-in when set. The reference dashboard adds the mode-card treatment (WIP-17) and says `plan` in words beside the dot. No consumer splices a glyph into the project name (BADGE-11); each occupies its own slot.

A row has words where a tab has two channels, which is why the sessions view is where the permission axis surfaces at all (PERM-02) and the terminal says nothing about it. The dashboard card also names what a pending block waits on (`question` or `permission`, HOOK-03g), or the API error a turn stopped on (HOOK-16), and counts the background tasks a turn ended with (`background ×2`, HOOK-02a). The text-only rows lead with the tab's hourglass instead (TITLE-06).

#### `WIP-13`

Each `wip` record shall carry an `agent_color` field (the color the user set with Claude Code's `/color`, PROV-09), or null when none is set. It is sessions-view metadata for consumer dashboards, not a painted surface: the pane's badge/tab color stays the activity color (BADGE-09), so the user's aesthetic color surfaces only in the sessions view. The reference dashboard (WIP-10) honors it as the session's identity color (a colored label echoing Claude Code's own `/color` framing, distinct from the status dot), using the raw color name as a CSS color (an unrecognized value simply renders no fill).

#### `WIP-14`

The plugin shall persist the most recent turn's *full* text (`latest_turn_full`) alongside the single-line excerpt (WIP-11), written at the same hook time from the same source and cleared by the same fresh-start wipe (HOOK-08a). `serve` shall expose it at `GET /turn/<hash>` (same loopback bind and WIP-18 access model as `GET /wip.json` / `GET /icon/<hash>`, WIP-04 / WIP-08), returning `{ hash, role, text, at }`, where `text` is the full turn (bounded generously, with a trailing ellipsis when clipped) and `role` / `at` mirror the record's `latest_turn`. The bulk `/wip.json` payload stays single-line so the cross-session feed stays small (WIP-11); the full text is fetched only on demand, when a consumer expands a session (the reference dashboard does this on card expand, WIP-10). A hash with no recorded turn yields `404`; a turn stored before this field existed falls back to the excerpt. Rationale: the session scan wants one scannable line per session, but a user drilling into one session wants the whole thing; splitting bulk excerpt from on-demand full text serves both without bloating every poll.

#### `WIP-15`

Where the reference dashboard (WIP-10) has more than one active session for the same project, it shall collapse them into a single stack in place of separate cards, the most-recently-active session shown in front, the others tucked behind and brought forward on demand (click or keyboard). The collapse is presentation-only: every session stays individually represented (one card each, WIP-10) and independently focusable/forgettable, and a stack of one is an ordinary card.

**Hovering a tucked-behind card shall bring that card forward**, above the front one, so the reader sees the actual card rather than a summary of it; a click still commits the raise, and keyboard focus gets the same reveal. It comes forward *in place* rather than sliding into the front card's position: the visible peek is only ~11-13px, so translating the card by that much moves it out from under the pointer, which drops the hover and oscillates. What this replaces is a floating tooltip carrying the tucked card's task and latest turn: a second, partial rendering of a card the reader could be shown instead. Rationale: concurrent sessions on one project are the common case for a heavy user, and one project-stack per column keeps the sessions scannable instead of paying a full card for each near-duplicate.

**WIP-16 (retired in 3.0).** The reference dashboard organized the sessions by correlated route group (WIP-02), each group beneath its label, the most recently active first, with the ungrouped in an unlabeled section after them. Headings pulled the eye to themselves and split the status order (FOCUS-06) into one list per group, so the dashboard draws one list; the route still shows on each card.

#### `WIP-17`

In the reference dashboard (WIP-10) a session in a declared mode that has a ribbon (STATUS-09) shall carry a mode-card treatment that echoes it: a tint in the mode's `band` hue from `MODE_SPECS`, the hue the ribbon draws in, so the card and the band read as one mark. `retro` has no ribbon, so its card stays plain and its glyph is its mark, as on the tab.

Through 2.x the card echoed the pane instead, with a centered watermark streamed from the pane's own asset at `GET /mode-bg/<mode>`. 3.0 paints no pane (RENDER-05, retired), so the watermark and the route went with it.

#### `WIP-19`

Where the browser provides a document picture-in-picture surface, the dashboard shall offer the **tab stack**, an always-on-top window carrying the same sessions: every session the dashboard shows, in its order with the same rule above the parked and finished (WIP-10), stacked in one column, with the same sort switch in its top line, which sorts both views. Each session shall be a **tile drawn as that session's status panel**, read from `GET /panel/<hash>` (WIP-22), in the terminal's own ground and the band's hues, with the prompt's rule between tiles: a declared mode drawing the whole tile as the band's slab (STATUS-09: a row of its hue above and below, and the mode's glyph and label in bold in the gutter under the project, beside its note, on a row of their own when there is none), the head row (the activity dot, then the project in bold, the branch in its sync color and linked, never wrapped, and the task, truncated first, then the age), and the status lines (STATUS-01) hung four cells in from the project, as the band hangs them past its toggle's cells (STATUS-06), each ref bold with a dashed underline, and linked through its title as in the band. A click on the head row outside its links and buttons shall show or hide the session's latest turn (WIP-11), rendered as Markdown under WIP-20's escaping, so a link reads as its label and opens on a click rather than showing its address. The band's web and code buttons (STATUS-08, pressed through `POST /open`, WIP-23) shall be drawn as the band's chips, docked at the tile's top right at the end of the head row, and inverting whole under the pointer. A `go` chip (raise the session's window, FOCUS-01, only for a focusable session) shall take the age's place while the head row is under the pointer or holds the focus, and be absent otherwise, so a resting stack carries only the band's two. The session's own links (STATUS-11) shall be drawn ahead of the chips, as in the band. The band's order toggle (STATUS-06) is not drawn on a tile: the order is one setting in the user config, which a tile's status lines already follow, since they are `/panel`'s `lines` (STATUS-03 *Order*), so a toggle per tile would be one switch drawn once per session, and flipping it from the browser would take a serve route that writes the user config, which no route does. Each button names what it does in a tooltip shown at once on hover or focus. A parked or finished session's tile (STATE-15) shall fold to one dimmed line on its hue: the mode's glyph, the project, the note, then the task, with its buttons and status lines shown only under the pointer or with its turn expanded, since it asks nothing of the user and must never be the loudest tile. The age is rounded to what a glance needs (`<1 min`, `~12 min`, `~3 hr`, `~2 days`) rather than ticking in seconds on every poll. A tile shall read its panel at most once per the band's own poll interval (STATUS-06), and again at once when the session's record shows a new mode, note, task, or branch.

The tab stack is the answer to the one thing a browser tab cannot do: stay visible while the user works in the editor the dashboard is reporting on. A tile that is the band is what makes it worth glancing at: the band is the one view of a session that carries what it is working on and where it lives, and the tab stack is where the user sees more than one session's band at a time. Drawing it as the band draws itself, rather than as a card about it, is what lets a glance from the terminal to the stack read the same marks.

#### `WIP-22`

`serve` shall answer `GET /panel/<hash>` with what `beacon status-panel` (STATUS-06) prints for that session: the head row and its status lines, as JSON. The hash shall name a session whose anchor is recorded; any other is a `404`, as the band draws nothing for a session with no state. The read is the band's own, scoped to the named session for the length of the request (as the idle sweep scopes a park, WIP-21), so it reads that session's state and local git and nothing else: no forge, no `resolve_url` (STATUS-02).

#### `WIP-23`

`serve` shall accept `POST /open` with a session hash and a button (`web` or `code`) and run that button's verb (`open-url` / `open-code`, STATUS-08) against the session's recorded anchor, answering whether it opened and, when not, the verb's own message. The request shall carry no command and no path: the directory is the session's anchor and the command is the user's `buttons.<name>.cmd`, so nothing a browser sends reaches a command line. A hash with no anchor, or a button other than the two, shall be refused without running anything. Rationale: the buttons are what make a tile the band rather than a picture of it, and the anchor is already the directory the band's buttons open, so a dashboard press and a band press open the same thing.

#### `WIP-20`

When a consumer expands a session, the dashboard shall render the turn text (WIP-14) as Markdown (headings, lists, tables, fenced code, emphasis and links) because the text is a Claude Code turn and was written as Markdown. It shall escape the text as HTML before applying any formatting, and shall render a link only where its target is `http`, `https`, a root-relative path, or a fragment. The turn is transcript-derived and beacon never interpreted it: whatever a session read from a page, a forge, or a tool response can reach this renderer, so the escape is what keeps a turn from reaching the dashboard's own origin, which holds every session's text and the focus route. This is the opposite treatment from WIP-11's single-line excerpt, which strips its markers instead: one line in a scannable list wants no markup, and the expanded view wants all of it.

The card's two axes ride disjoint surfaces, mirroring the tab: the tint answers to `mode`, while the accent bar and dot answer to `color_state`. A moded session that goes `blocked` therefore keeps its mode treatment *and* turns its dot red.

Such a session shall **not** be hoisted into the attention band. That is not the mode outranking the signal (the card already shows blocked); it is that the band's red glow paints over the tint, which is the only place the mode is legible on this surface besides its glyph. The loudness is spent where it costs nothing: on dev-cycle cards that have no treatment to lose.

#### `WATCH-01`

When the user invokes `watch [--interval <secs>] [--since <when>] [--all]`, the plugin shall render the `wip` snapshot as a live view that refreshes in place until the user quits, windowing per WIP-03/05 with `--interval` setting the refresh cadence (default 1s). An interrupt shall quit it on every platform, and where the terminal can hand the plugin a single keypress it shall also quit on `q`, the affordance worth offering where it costs one keystroke, not a capability worth degrading the command over. It is interactive by definition: it shall require an interactive terminal (stdout is a TTY) and otherwise exit pointing the user at `wip`. It shall own its render loop and repaint only the rows that changed against the previous frame, so idle sessions produce no output; it shall restore the terminal (cursor, alternate-screen buffer, canonical mode) on every exit path.

#### `WATCH-02`

`watch` shall order sessions as a flat recency feed (most-recently-active first), so a session that transitions rises to the head. The announced tack route (WIP-02) shall be shown only when it carries signal beyond the project name: suppressed when the route slug equals the project name, whole or last path segment, case-insensitively, since a route named for its project merely echoes it.

#### `COLOR-01`

For the plugin's human-readable output (`wip`, `watch`), color shall resolve by precedence: an explicit global `--color=auto|always|never` flag wins; otherwise the environment conventions apply (`NO_COLOR` forces off, `FORCE_COLOR` / `CLICOLOR_FORCE` force on); otherwise color follows whether stdout is a TTY. This lets a pipe-wrapping consumer (e.g. `watch --color`) keep color via `--color=always` or `FORCE_COLOR`, while redirects and pipes stay plain by default. `watch` forces color on (WATCH-01) unless `--color` has explicitly pinned it.

### 3.9 Session focus (FOCUS)

Clicking a session in the dashboard brings that session's terminal surface to the foreground. The browser cannot focus a native window, but the always-on `serve` process (WIP-07) runs on the same machine and can, so the dashboard POSTs to it and `serve` dispatches to the active render adapter's focus operation. The mechanism is render-agnostic: a future tmux or kitty adapter would record its own focus handle and supply its own focus operation, leaving these requirements unchanged.

#### `FOCUS-01`

When the service receives a `POST /focus` request naming a session by its per-pane hash, the plugin shall resolve that session's recorded focus handle (FOCUS-02) and invoke the active render adapter's focus operation for it. If the named session has no recorded handle, the service shall respond that the session is not focusable rather than attempting a focus.

#### `FOCUS-02`

When a session starts under a render adapter that can address its own surface, the plugin shall record a focus handle for that session: the adapter-specific token that identifies the surface. A session with no recorded handle (e.g. a non-iTerm terminal) is not focusable. The iTerm2 handle and its storage are specified in §4 / §6.2.

A recorded handle that does not match the adapter's own token shape shall be treated as no handle at all: the session is not focusable (FOCUS-03), and no consumer acts on the value. Rationale: the handle lives in a state file, so its shape is a property to establish on read rather than one the writer can vouch for. The iTerm2 adapter puts it in an AppleScript double-quoted literal, where a quote closes the literal and appends whatever follows to a script running under the user's iTerm2 Automation grant (`do shell script` is reachable from there). Stating it as one property of the read, rather than as a check each consumer performs, is what keeps `focusable` from advertising a handle the focus route would refuse.

#### `FOCUS-03`

The `wip --json` payload shall carry a per-session `focusable` boolean derived from whether a focus handle is recorded, and shall not expose the handle itself; the dashboard sends the session hash back to `POST /focus`, which resolves the handle server-side.

#### `FOCUS-05`

`beacon focus <hash>` shall resolve and raise a session as `POST /focus` does (FOCUS-01), exiting non-zero with the reason (`bad hash`, `not focusable`, or the adapter's error) when it can't.

Rationale: a script or a terminal with no dashboard open has no browser and no `serve` in the loop, and needs the same operation the dashboard reaches over HTTP.

**FOCUS-06 (retired in 3.0.1).** `beacon pick` took the terminal for a full-screen, filterable list of every session in a status or recency order, raising the one chosen; `pick --json` handed the same list to the status panel's pane (FOCUS-08). It added a third view of the sessions beside `wip` / `watch` and the dashboard, which answer the same question, and the key that opened it (FOCUS-09) cost iTerm2's Clear Buffer on Command-K. The sessions view (`wip`, `watch`, and the dashboard) and `beacon focus` (FOCUS-05) remain the ways to find and raise a session.

**FOCUS-07 (retired in 3.0).** The `beacon` profile bound Command-Option-`]`, `[`, and `/` to `beacon switch --next`, `--prev`, and `--pick` as Run Coprocess actions, and carried a copy of the parent profile's Keyboard Map beside them, because iTerm2 replaces a dynamic profile's map rather than merging it. `pick` replaces the cycle, and a key that summons it from the shell (FOCUS-09) works in any terminal. The profile now carries no Keyboard Map, so a beacon pane keeps the parent profile's own bindings live rather than as a copy as fresh as the last render, and `install` rewriting the profile removes the keys an earlier install wrote. With them went the profile's baked interpreter and script path, which HOOK-14 and `doctor` read back.

**FOCUS-08 (retired in 3.0.1).** `/beacon switch` (STATUS-07) opened the other sessions in a pane of the status panel's own, drawn as `beacon pick` drew them (FOCUS-06), and raised the one chosen. It went with the picker it restated.

**FOCUS-09 (retired in 3.0.1).** Command-K at a zsh prompt in iTerm2 opened `beacon pick`: the app-wide layout (CLI-18) bound Command-K in iTerm2's `GlobalKeyMap` to send `ESC [107;9u`, and the shell integration bound that sequence to a zle widget; `pick_key` in the user config (`config pick-key`) named one more key. Nothing binds the sequence now, so where 3.0.0's binding is still in place Command-K types it into the pane; the layout audit takes the binding back (CLI-18), and a `pick_key` left in the config is ignored.

#### `FOCUS-04`

The `/focus` route shall carry the service access model (WIP-18) and one addition it needs as a mutating route: the rejection shall reach the caller as a response, so the service shall consume the request body before writing the reject: the connection closes after it, and closing one that still holds unread bytes aborts it on Windows, delivering a transport error in place of the 403. Rationale: a mutating endpoint reachable from any page the user's browser visits could yank window focus.

### 3.10 Session forget (FORGET)

A long-idle session lingers in the sessions view: a paused or aged-out pane the user has moved on from. `prune` (WIP-06) sweeps these in bulk by age, but the user often wants to clear one named session now, from the dashboard, rather than reason about an age cutoff. The close button on a timed-out card does this: the dashboard POSTs the session's hash to the always-on `serve` process (WIP-07), which deletes that session's state. It is the targeted counterpart to `prune` and parallels FOCUS: both are dashboard-driven actions the browser routes to the loopback server.

#### `FORGET-01`

When the service receives a `POST /forget` request naming a session by its per-pane hash, the plugin shall delete all per-session state for that session (every `<hash>.*` state file). The same operation shall be available as the CLI verb `forget <hash>`. A forgotten session repaints on its next hook event, exactly as after a prune; the operation is idempotent, so forgetting a session with no state on disk reports success rather than an error.

#### `FORGET-02`

The plugin shall accept only a well-formed per-pane hash (the hex token the `wip --json` payload exposes), refusing any other value before touching the filesystem, so the state-file glob cannot be steered outside the state bucket. Unlike `prune` (WIP-06), `forget` carries no current-session protection; it removes exactly the named session, since the dashboard only offers it for sessions other than a live, active one.

#### `FORGET-03`

The `/forget` route shall share `/focus`'s access model exactly (WIP-18 plus FOCUS-04's body drain). Rationale: a mutating endpoint that deletes state must not be reachable from an arbitrary page the user's browser visits.

---

### 3.11 Session-scan performance (PERF)

The session scan behind `wip` / `serve` (WIP-01) and the dashboard's polling of `GET /wip.json` (WIP-04) runs on every refresh, so its cost is felt directly as dashboard latency. These objectives bound that cost; they constrain *how fast*, not *what* the scan returns (WIP-01 owns the payload).

#### `PERF-01`

The cost of a session scan shall scale with the number of sessions it **emits** (those inside the activity window, WIP-03), not the total number of sessions with state on disk. A machine that accumulates hundreds of stale sessions shall not slow the surfacing of the recent few: adding stale history is sub-linear in the emitted path.

#### `PERF-02`

To meet PERF-01 the scan shall avoid per-stale-session work: it shall derive every session's last-activity from a single directory scan (not a per-session glob of the whole state dir); determine the emitted set without the per-session git branch probe (branch feeds neither the dedup nor the window); and probe git for the branch only for emitted sessions, memoized per working directory (branch is a property of the directory, not the session).

#### `PERF-03`

`beacon wip --timing` shall print a scan-timing breakdown to stderr (per-phase durations plus session and git-probe counts) and shall not alter the payload. It is the instrument for verifying PERF-01/02 and catching regressions.

#### `PERF-04`

Reference budget (not a hard gate; hardware- and session-count-dependent): on a warm filesystem the default-window `wip --json` should complete within a few hundred milliseconds for several hundred sessions, dominated by the cheap read pass and a git probe per *emitted* cwd. The `--timing` breakdown (PERF-03) is the measurement of record.

### 3.12 State backup / restore (DUMP)

Where `wip` / `serve` (WIP) emit a *derived* sessions view, windowed (WIP-03), deduped per Claude session (WIP-01), tack-joined (WIP-02), and shaped into a display record that omits raw fields, `export` / `import` are a **lossless** backup and restore of the state-file directory (§6.2) itself. The two surfaces read the same files but answer different questions: WIP asks "what is being worked on right now," DUMP asks "reproduce this state store elsewhere." DUMP is the state store's own persistence contract; it is not a painted surface and, like WIP, invokes no render adapter.

#### `DUMP-01`

When the user invokes `export`, the plugin shall emit a single JSON object `{ schemaVersion, exportedAt, generator, dataDir, sessions[] }` capturing **every** session with state on disk: no activity window, no per-session dedup, no project-anchor filter (unlike WIP-01/03). Each session record shall carry its per-pane `hash`, its `claude_session_id` (or null), a `last_activity` ISO timestamp and raw `mtime` (the newest across the session's state files), and a `fields` map of every `<hash>.<field>` file's **raw text, verbatim**. The `cache/` directory (§6.2) is excluded; it is regenerable per-pane state (engagement markers), not source-of-record. Rationale: a restore must reproduce byte-for-byte what the plugin reads, so the export stores raw content rather than the derived WIP record, which would lose overrides, staging, and attention markers.

#### `DUMP-02`

`export` shall write to stdout by default, or to `--out-file FILE`; it shall gzip the output when `--compress` is given or the path ends `.gz` (matching the tack-backup convention, so a beacon and a tack backup sit side by side). The `schemaVersion` shall be an integer the importer checks, so a later privacy or shape change can tell pre-change full-fidelity dumps apart. The record's `claude_session_id` is the join key to a tack export's `sessions[].id` (the same id tack announces the binding under, WIP-02): a beacon dump supplies the *observed* session layer (status, latest turn, cwd/branch, activity times, focus handle) over tack's *planned* layer (routes, tacks, deliverables), correlated on that field.

#### `DUMP-03`

When the user invokes `import FILE`, the plugin shall read the export (transparently decompressing a gzipped file, detected by magic bytes) and restore each session record's `fields` to `<hash>.<field>`, setting each file's mtime to the record's recorded `mtime` so the restored sessions preserve the activity-window signal (WIP-03) rather than appearing freshly active. It shall be **non-destructive** by default: a session already present on disk is skipped (a restore cannot clobber live sessions), and `--force` is required to overwrite; state files not named in the export are never removed. It shall refuse an unrecognized `schemaVersion` rather than guess at a format it cannot faithfully restore (per the no-fallbacks convention), and shall reject any record whose hash is not the expected hex form or whose field name would resolve outside the state directory (path-traversal defense on a crafted export), counting rather than writing them.

#### `DUMP-04`

The plugin shall treat an export as a sensitive artifact, writing it with the same owner-only permissions as the state it carries (§6.2). `export` and `import` are full-fidelity by design: the export contains raw conversation text (`latest_turn`, `latest_turn_full`, a mode's note) and local filesystem paths (`transcript_path`); the raw payload *is* the product for a restore, so the control is how the artifact is stored and shared, not dropping fields. This is the deliberate exception to the shape-not-payload default that governs derived logs; a future shape-only export for analytics would be a separate surface with its own `schemaVersion`.

### 3.13 Diagnostics (DIAG)

Every external command beacon runs is swallowed on failure, so a display problem can never crash a Claude Code hook (NFR-06). That guarantee is why a persistent failure can go a whole session unnoticed: the swallow is correct, the silence is not. DIAG is the other half: a record of what was suppressed, and the command that reads it back.

#### `DIAG-01`

The plugin shall record each swallowed external-command failure to `<DATA_DIR>/logs/errors.log` as one JSON object per line, carrying `at` (UTC ISO-8601), `op` (the failing operation as `<subsystem>.<detail>`, e.g. `cli.set-name`), `detail` (the error text), `exit` (the exit status, where the failure was a non-zero exit rather than a raised exception), and `session` (the per-pane hash). A non-zero exit is recorded as well as a raised exception: the render CLI reports a failed iTerm2 operation by exiting non-zero with stderr, so a record keyed only on exceptions would miss the failure class this log exists for.

#### `DIAG-02`

Where a `detail` spans multiple lines or exceeds the per-record cap, the plugin shall flatten it to a single line and truncate it, keeping each record well below `PIPE_BUF`. Concurrent sessions append to one file, and POSIX guarantees an atomic append only below that size; a record that exceeds it interleaves with another session's and renders both unparseable.

#### `DIAG-03`

While the log exceeds its size cap, the plugin shall trim it to its most recent entries. The tail is what `doctor` reports on, and a repeating failure has already made its own older entries redundant.

#### `DIAG-04`

The plugin shall record failures of operations it shells out to (the render CLI, `osascript`, `git`, and resolver providers, NFR-05) and failures of its own writes that it swallows to satisfy NFR-06, such as the unprompted state sweep (WIP-06): a sweep that cannot write its stamp file stops pruning silently, and state then accumulates for every pane ever opened, which is the failure the log exists to surface. It shall not record ordinary absences: a state file that does not exist, a non-JSON line in a Claude Code transcript, or a project manifest it cannot parse are normal operation, and recording them would bury the failures the log exists to surface.

#### `DIAG-05`

When the user invokes `doctor`, the plugin shall report the state of the install: which `<DATA_DIR>` the current context resolved, whether a 2.x install is still writing the per-install dir 3.0 adopted from (§6.2), whether the state directory is writable, whether the `$PATH` wrapper is present (CMD-13), whether every installed entry point still reaches the loaded plugin root (HOOK-14), and whether a 2.x `statusLine` still runs `beacon statusline` (STATUS-01). The entry-point row reports what the SessionStart banner leaves out: which surfaces are behind and which path each still reaches, rather than that something is. Where the iTerm2 adapter applies, it shall also report whether iTerm2 is installed and running, whether the `beacon` dynamic profile is present (§6.6), whether the session's recorded pane handle (FOCUS-02) is still reachable through Apple Events, and whether Claude Code's status setting matches the tab look (RENDER-06b), which a settings sync can overwrite after `install` wrote it. While `tab.rich` is on (TITLE-08) the iTerm2 rows shall also name the installed version, reporting it *bad* when it is older than rich tabs need (NFR-13); report whether `beacon` is iTerm2's default profile (CLI-18d), *warn* when it is not, since a window opened in any other profile draws no rich lines; and report whether Claude Code's status reports are on (RENDER-06c) in place of the tab-look row. The last two are the end-to-end checks: *installed* and *running* can both hold while every session lookup fails. It shall also report whether iTerm2 is *loading* that profile: through iTerm2 3.6.x a profile was dynamic if it carried the `Dynamic` tag, and 3.7.0 moved that to an `Is Dynamic Profile` key its loader writes, so a profile iTerm2 saved before the upgrade is read as an ordinary saved profile that holds the Guid its own file declares: the loader skips the file, the pane keeps a frozen copy, and a bare `refresh-iterm-profiles` (CMD-23) rewrites files nothing reads. The remedy the row names shall be `refresh-iterm-profiles --remigrate` (CLI-19), which re-arms the migration iTerm2 repairs these with. The check compares the Guid of each installed profile against iTerm2's saved profiles and shall be skipped where iTerm2 has never run 3.7.0, since the key means nothing there.

#### `DIAG-06`

When the user invokes `doctor`, the plugin shall report the errors recorded within its `--since` window, grouped by `op` with an occurrence count and the most recent entry, each accompanied by the advice for that operation; a check that can fail without an actionable next step wastes the reader's time. `--json` shall emit the checks and the entries as one machine-readable object.

#### `DIAG-07`

Each check shall report one of three states: *ok*, *warn* (a condition the user may want to act on but that leaves beacon working, such as a wrapper not yet installed or iTerm2 not running), and *bad*, a broken install. If any check reports *bad*, or any error falls within the window, then `doctor` shall exit non-zero, so it can gate a health check rather than only inform a reader. A *warn* alone shall not fail the run: a machine without the optional half of the install is working as specified (DIAG-08), and a health check that fails on it cannot be left switched on.

#### `DIAG-08`

An adapter that does not apply shall not read as a fault: on a box without iTerm2 the sessions view is the whole supported surface (NFR-06), and `doctor` shall report that state as healthy.

---

## 4. iTerm2 adapter requirements

The first deliverable adapter targets iTerm2 on macOS with zsh. Section 4 collects every requirement that depends on iTerm2 specifics: escape sequences, OSC payloads, plist quirks, profile layouts. A future adapter for tmux / kitty / a web dashboard would replace §4 entirely while leaving §3 untouched.

### 4.1 Pane anatomy

beacon writes to a small fixed set of surfaces of an iTerm2 window. Which surface carries which axis follows from one fact about how these are read: **with many tabs open, only one pane is visible at a time.** The tab strip is therefore the only place a session can signal to a user who is looking elsewhere, and it has exactly two slots: its **color** and the **glyph** on line 1 of its label. There are exactly two axes, so they take one slot each:

| Slot | Axis | Why this one |
|:---|:---|:---|
| Tab **color** | `activity` | The only **pre-attentive** channel (the one a user reads across every tab at once without scanning each), so it answers the one question worth answering in parallel: does this need me now. One meaning everywhere. |
| Tab **glyph** | `mode`, else a space | Declared and stable (what a persistent character is good at) and iconic, so it names *which* phase without a legend. Serial by nature: you read it a tab at a time. |

Nothing arbitrates between them: both are always readable, so `release · blocked` paints a red tab beside a 🚀. A third axis does not fit: the permission axis (PERM-01) is observed and published but paints neither channel (PERM-02). Inside the focused pane the mode's second surface is the status panel's ribbon (STATUS-09), which Claude Code draws rather than iTerm2; until 3.0 it was the pane background (RENDER-05, retired). The badge is opt-in and off by default (BADGE-15). Every other surface is owned by Claude Code, the user's profile, or other tools, and beacon shall not touch them:

```text
  ● ● ●   🚀 project                                 ← §4.8 window title (line 1)
┌─[ 🚀 project ]──────────────────────────────────┐ ← §4.6 tab color = activity
│ [    task    ]                                   │   §4.8 glyph = mode (TITLE-06)
├─────────────────────────────────────────────────┤
│                                       ┌────────┐│
│   pane content                        │ project││ ← §4.3 badge (opt-in, off
│                                       └────────┘│   by default, BADGE-15)
│ ▓▓ ⏸ paused · note ▓▓▓▓▓▓▓▓▓▓▓▓▓▓▓▓▓▓▓▓▓▓▓▓▓▓▓▓▓▓│ ← §4.9 ribbon = mode (STATUS-09)
│   project · branch · task                       │   §4.9 status panel
│ > prompt                                        │
└─────────────────────────────────────────────────┘
```

| Area | Section | Namespace | Purpose | Mechanism |
|:---|:---|:---|:---|:---|
| Badge | §4.3 | `BADGE` | At-a-glance "where am I" + the activity color; **opt-in, off by default (BADGE-15)**, or one line another tool sets (BADGE-16) | OSC `SetBadgeFormat` + `SetUserVar` for text; OSC `SetColors=badge=` for the color. The base profile (§6.6) carries badge sizing |
| Tab color | §4.6 | `TAB` | The activity color, and the one surface visible from a tab the user isn't in | OSC `SetColors=tab=` |
| Window title + tab label | §4.8 | `TITLE` | Two-line tab label (`project` over `task`) led by the **mode glyph**, a block glyph, or in the dev cycle a background-work glyph (TITLE-06); the same string is the OS window title, which under the pinned Minimal style (CLI-18) reaches only the Dock's right-click menu | Session `name` set to the interpolated two-line title template (`TITLE_FORMAT`, TITLE-05) via Apple Events (`set-name`); the base profile disables OSC title-setting (`Allow Title Setting: false`) so Claude's title OSC can't overwrite it, and surfaces the name via `Title Components: 1` |

Inside Claude Code, beacon's one surface is the **status panel** in the band above the prompt (STATUS-06): this session's declared mode (STATUS-09), project, branch, task, and status lines, drawn by a hooks module rather than painted into the pane, so it reads the same in any terminal. Until 3.0 an iTerm2 status bar and Claude Code's `statusLine` row carried the same context (§4.4, STATUS-05); the panel replaced both.

beacon shall **not** write to: terminal foreground color, pane background, tab title, cursor color/shape. These are Claude Code's domain or the user's profile (foreground, background, cursor). Through 2.x the pane background was the one exception, painted in a declared mode by swapping into that mode's profile (RENDER-05, retired); 3.0 hands it back to the user's profile in every mode. Badge and tab color carry the same activity state on different scopes (the badge is per-pane, visible inside the pane and in Mission Control; the tab color is per-tab, visible in the strip), which is why the badge is redundant enough to default off.

### 4.2 CLI: `beacon-iterm` (CLI)

The CLI is the only writer to iTerm2. It exposes one subcommand per surface beacon writes to, plus out-of-band control actions like focus.

#### `CLI-01`

The system shall expose a single executable `beacon-iterm` with subcommands for every iTerm2 surface beacon writes to.

#### `CLI-02`

All escape sequences shall be written to `/dev/tty`. Where opening it raises `ENXIO` (the CLI has no controlling terminal of its own, which is what a process spawned with `setsid` reports, Claude Code's `Bash` tool among them), the CLI shall write to the controlling terminal of the nearest ancestor that has one, so a surface still reaches the pane the session is running in. When neither is reachable, the CLI shall fall back to stdout so the tool remains usable in piped contexts.

#### `CLI-03`

When invoked as `beacon-iterm uservar <name> <value>`, the CLI shall publish `user.<name>=<base64(value)>` via `OSC 1337 SetUserVar`. An empty `<value>` is allowed and sets the variable to the empty string. When `<value>` is omitted, the CLI shall **unset** the variable (`SetUserVar=<name>`, no `=`), which iTerm2 3.7.10 reads as removing it, so an interpolated string testing it against `null` (TITLE-08) sees it gone. Rationale: a set-but-empty variable and an absent one are different to the expression a rich tab line evaluates, and rich line 1 falls back from the plugin's label to the shell's only when the label is absent.

#### `CLI-06`

When invoked as `beacon-iterm badge-format <template>`, the CLI shall set the per-session badge format via `OSC 1337 SetBadgeFormat=<base64(template)>`. The template may reference user variables as `\(user.foo)`; iTerm2 re-evaluates the template whenever any referenced variable changes.

#### `CLI-07`

When invoked as `beacon-iterm clear`, the CLI shall reset the surfaces it controls: badge color to default and tab color to default.

#### `CLI-08`

Re-invoking the CLI with the same arguments shall produce the same iTerm2 effect (idempotent).

#### `CLI-09`

The CLI shall require no environment variables to operate. It shall exit non-zero with a clear error message on invalid arguments and shall not silently fail.

#### `CLI-10`

When invoked as `beacon-iterm badge-color <hex|default>`, the CLI shall set the per-session badge color via `OSC 1337 SetColors=badge=<hex>` (or `=default` to revert). The hex is 6 digits without a leading `#`.

#### `CLI-11`

When invoked as `beacon-iterm tab-color <hex|default>`, the CLI shall set the per-tab color via `OSC 1337 SetColors=tab=<hex>` (or `=default` to revert). The hex is 6 digits without a leading `#`. iTerm2 binds tab color to the tab containing the calling session; in multi-pane tabs the most-recent painter wins, which the user is expected to manage via a tabs-not-panes workflow (one Claude session per tab).

#### `CLI-12`

When invoked as `beacon-iterm uservar-batch <name>=<value> …`, the CLI shall publish each argument via the same OSC 1337 `SetUserVar` mechanism as CLI-03, in a single process invocation. An argument with no `=`, or with an empty name, is skipped. This reduces flicker when a render paints several user vars at once, where sequential CLI invocations produced visible incremental redraws.

#### `CLI-14`

When invoked as `beacon-iterm set-profile <name>`, the CLI shall switch the current session's profile via `OSC 1337 SetProfile=<name>`. The named profile must exist in iTerm2's DynamicProfiles directory; iTerm2 silently ignores unknown names, which the plugin treats as a fatal install-time misconfiguration rather than a runtime error. The plugin uses this to switch a session into the `beacon` profile (badge sizing + switcher keys) without making it iTerm2's default (§6.6).

#### `CLI-15`

When invoked as `beacon-iterm set-name <session-id> <name>`, the CLI shall set the name of the iTerm2 session whose unique id is `<session-id>` to `<name>`, locating the target by enumerating sessions (accepting either the bare GUID or a full `ITERM_SESSION_ID`). `<name>` may be an iTerm2 interpolated string (e.g. `\(user.beacon_project)\(user.beacon_task)`), which iTerm2 re-evaluates as the referenced variables change. This is an Apple Events operation (via `osascript`), not an OSC escape: the session name is the one title surface with no OSC verb, and it must bypass the profile's `Allow Title Setting: false` (TITLE-03). When no session matches, the CLI shall exit non-zero.

#### `CLI-16`

When invoked as `beacon-iterm --help` (`-h`, `help`), the CLI shall print the usage text and exit zero. When invoked with no arguments, the CLI shall print the same usage text to stderr and exit non-zero.

#### `CLI-17`

When invoked as `beacon-iterm focus <session-id>`, the CLI shall bring the iTerm2 session whose unique id is `<session-id>` to the foreground, selecting its pane, tab, and window and activating iTerm2. It shall locate the target by enumerating sessions with no side effects, then perform the selection; selecting a window mid-enumeration reorders iTerm2's window list and invalidates the in-flight session reference (iTerm2 raises `Invalid index (-1719)` on nested split layouts). When no session matches `<session-id>`, the CLI shall exit non-zero. This is an Apple Events operation (via `osascript`), not an OSC escape sequence: the one CLI action that addresses iTerm2 out-of-band rather than writing to the calling pane's tty.

#### `CLI-18`

When invoked as `beacon-iterm configure`, the CLI shall audit the app-wide iTerm2 preferences the tab signal + two-line label are tuned for, reporting for each whether the current value matches the recommendation, and exit non-zero when any differs:

| Setting | Key | Type | Want | Why |
|:---|:---|:---|:---:|:---|
| Shells may title their tab | `Allow Title Setting`, in the profile a new shell opens with | boolean | `1` (unset is on) | a plain shell titles itself with OSC 0 (§6.5), which iTerm2 drops on a profile that refuses terminal-set titles. The profile is the default, or, while `beacon` is the default (CLI-18d), the one it inherits from: `beacon` itself refuses them on purpose (TITLE-03). It is the one key of a user's own profile beacon writes: `defaults` can't reach into `New Bookmarks`, so the write puts the array back with only that key changed, and a default that is no saved profile is left alone |
| Tab bar always visible | `HideTab` | boolean | `0` | iTerm2 hides the bar at one tab per window (where a single-pane session lives), taking the tab color and two-line label with it |
| Minimal tab style | `TabStyleWithAutomaticOption` | integer | `5` | Minimal paints the state color as the tab's whole background rather than a tint, which is the most legible the signal gets in a left strip; beacon's tab weights (TAB-04) are tuned for that area. `5` is `TAB_STYLE_MINIMAL` in iTerm2's own enum; the Theme popup's item order is *not* the enum, so the value comes from the enum |
| Tabs on the left | `TabViewType` | integer | `2` | a tall left strip is the natural home for many tabs; the tab color reads as a scannable column |
| Left strip width | `LeftTabBarWidth` | float | `300` | a wider start than iTerm2's 150pt default, which leaves line 2 of the label (the task, TITLE-05) almost no width to be read in. It is a starting width, not a final one: dragging the strip's inner edge is the only thing that writes this key, so it is written only while unset and any width the user settles on counts as aligned (`initial`, CLI-22) |
| Custom tab font size | `UseCustomTabBarFontSize` | boolean | `1` | the switch that lets the size below take effect |
| Tab-label font size | `CustomTabBarFontSize` | float | `16` | default labels are unreadably small in a left strip. The size is the user's (CLI-18a) |
| Taller tabs | `DefaultTabBarHeight` | float | `52` | gives the two-line label room to show both lines (TITLE-05). Derived from the font size (CLI-18a) and the vertical padding (CLI-18b) |
| Taller tabs (Minimal side strip) | `CompactMinimalTabBarHeight` | float | `52` | the per-tab height iTerm2 3.7.0 on gives a Minimal left/right strip (the layout the rows above recommend) in place of `DefaultTabBarHeight`; at its 38pt default line 2 of the label is clipped. Both keys are audited because which one iTerm2 reads depends on its version, and both take the height derived from the font size (CLI-18a) and the vertical padding (CLI-18b) |
| Softer selected-tab underline | `MinimalSelectedTabUnderlineProminence` | float | `0.4` | Minimal draws a double underline under the selected tab whenever any tab carries a color, which under beacon is always, at 0.75 × this value; at iTerm2's default of `1` it is the brightest mark in the strip. Softened, it still marks the selected tab |
| Stronger selected-tab outline | `MinimalTabStyleOutlineStrength` | float | `0.8` | in a left strip Minimal draws a line above and below the selected tab at this alpha. A beacon tab's fill reports its session's activity, so the selected tab shares its fill with every tab in the same state; these lines are what single it out, and at iTerm2's default of `0.2` they are too faint to find |
| Unselected tab labels readable | `ColoredUnselectedTabTextProminence` | float | not `0.3` | with any tab colored, Minimal and Compact draw the selected tab's label pure white and the rest white at this alpha. 3.0 wrote `0.3`, which fades an unselected project name to about 2:1 against its fill; iTerm2's own `0.5` keeps it near 3:1, and the selected label still leads, in full white with its outline. Only `0.3` reads as drift, and the write deletes the key, handing it back to iTerm2's default, so any value the user chose is left alone. Claude Code's colored task line is drawn apart and keeps its color |
| No close button on a tab | `TabsHaveCloseButton` | boolean | `0` | the strip is clicked all day to focus a session, and an errant click on a close button ends one; ending a session is something the user does deliberately |
| No tab tooltips | `DisableTabBarTooltips` | boolean | `1` | the tooltip repeats the project and task the two-line label already shows, and pops over the neighbouring tabs being scanned |
| HTML tab titles | `HTMLTabTitles` | boolean | `1` | renders the `<b>` project accent in the two-line tab label (TITLE-05) |
| No per-pane title bars | `ShowPaneTitles` | boolean | `0` | a split pane's title bar draws the session name on a single line, so line 2 is dropped (TITLE-05); before iTerm2 3.7.7 it also showed the `<b>` accent as a literal tag. The tab label carries the same name in full, and the tab is the surface a session is scanned from. The user can opt back in (CLI-18c) |
| No window name atop the tabs | `ShowWindowNameBesideTabs` | integer | `0` | from iTerm2 3.7.8 the default (`1`, "When a custom name is set") also draws the automatic window title in the strip atop a left tab bar. That strip is one line tall and the session name is two (TITLE-05), so it clips line 1, the project, off the top, and what survives repeats the selected tab's label. `0` is `iTermWindowNameBesideTabsModeNever`, which keeps the window title to the Dock's right-click menu |
| ⌘K clears the buffer | `GlobalKeyMap` entry `0x6b-0x100000-0x28-0x1` | key binding | unbound | 3.0.0 bound ⌘K here to send `ESC [107;9u` for the retired picker (FOCUS-09), which nothing reads now, so ⌘K types it into the pane in place of iTerm2's Clear Buffer. Only that binding reads as drift: a ⌘K the user bound to anything else is aligned. The write removes the one entry and writes the dictionary back with the user's other bindings, since `defaults` can't delete an entry, and writes nothing when the entry isn't beacon's; `reset-layout` (CLI-20) keeps clear of the user's key map |

The table is the recommendation for the default tab style. Given `--tab-style compact` or `--tab-style regular`, the CLI shall recommend `TabStyleWithAutomaticOption` = `6` (`TAB_STYLE_COMPACT`, "automatic + compact windows") or `4` (`TAB_STYLE_AUTOMATIC`, the Regular theme) in place of `5`, and shall drop `CompactMinimalTabBarHeight`, `MinimalSelectedTabUnderlineProminence`, and `MinimalTabStyleOutlineStrength`, which only the Minimal style reads (iTerm2 draws Compact, and Regular before macOS 26, with `PSMYosemiteTabStyle`, and Regular on macOS 26 with `PSMTahoeTabStyle`); every other row is unchanged. The plugin passes the style the user configured (TAB-04), so `beacon layout` and `install` recommend the layout the tab weights are tuned for. The CLI keeps no record of it: the style is an argument, like everything else the CLI is told.

These are global keys in `com.googlecode.iterm2`, not per-profile keys a dynamic profile can carry, so beacon cannot express them in its `beacon` profile. The bare form is **read-only** (the one CLI action that reads iTerm2 preferences rather than writing a surface) and names each drifted setting for the user. `install` (CMD-08) invokes it as a closing advisory step; its non-zero drift exit does not fail the install.

The audit reads the plist, which is the effective value only while iTerm2 is down: a running iTerm2 holds its own copy and rewrites the file from memory on quit. When iTerm2 is running the CLI shall therefore qualify an aligned reading, saying the values are on-disk and may differ from what the tab strip shows. A write that landed behind a live iTerm2 otherwise reads as applied right until it is discarded, and the same plist read backs the `--write` drift check, which then declines with `nothing to write`; that refusal shall carry the same caveat and name `--keys` as the way past it.

Whether the running check succeeds is the premise the whole `--write` orchestration rests on, so it shall ask iTerm2 itself through Apple Events rather than inspecting the process table: `pgrep -x iTerm2` never matches the running app, because macOS matches `-x` against the full executable path (`/Applications/iTerm.app/Contents/MacOS/iTerm2`). A false negative here inverts the one branch that matters, sending the write into a live iTerm2 (the clobber the orchestration exists to prevent) while reporting success. The detached helper polls by the same means, for the same reason.

The advice the CLI prints shall name the command the reader is expected to type. `beacon layout` (CMD-28) is that command; the CLI substitutes it when the plugin sets `BEACON_LAYOUT_COMMAND`, and otherwise names its own invocation for a standalone caller.

When invoked as `beacon-iterm configure --write`, the CLI shall apply the recommended values via `defaults write` (typed per the plist: `-int` / `-bool` / `-float`), after asking whether to restart iTerm2 now or apply at the next quit (CLI-22; `--yes` restarts now). Because iTerm2 rewrites the plist from memory on quit, clobbering any write made while it runs, the write shall happen only with iTerm2 **not running**: when iTerm2 is up, and the user chose to restart now, the CLI shall spawn a **detached** helper (`start_new_session`, surviving the SIGHUP iTerm2 sends its children) that polls until iTerm2 exits, re-invokes `configure --write --yes --keys <csv>` (which, finding iTerm2 down, performs the writes and relaunches), logging for debuggability to a temp file the CLI creates itself, exclusively and readable only by the owner, whose path it prints (a fixed name in the temp dir is one another local user can pre-create as a symlink for the truncating open to follow); and finally request the quit via Apple Events (`osascript`). beacon writes an iTerm2 preference by this path, by the deferred write (CLI-22), and by the migration re-arm (CLI-19), and none is **ever reached from a hook or render** (§6.6); `install` (CMD-08) invokes the layout write as its closing step. The `--keys` handoff (internal) carries exactly the selected settings across the restart. Every relaunch, here and in CLI-19 and CLI-20, shall start iTerm2 with an empty environment, so it gets launchd's per-user one as a Dock launch does: `open` passes the caller's environment to the app it starts, and a caller inside a Claude Code session would otherwise seed every later pane with that session's variables. This is the deliberate, resurrected form of the retired quit-write-relaunch orchestration (once `exclusive-configuration`, CMD-12).

#### `CLI-18a`

Given `--tab-font-size <pt>` (a whole number from 10 to 30, default `16`), `configure` shall recommend that size for `CustomTabBarFontSize` and a tab height derived from it for `DefaultTabBarHeight` and `CompactMinimalTabBarHeight`, in the audit, the write, and the deferred write alike. The plugin passes `tab.font_size` from the user config (CMD-32), so `beacon layout` and `install` recommend the size the user chose.

The height is derived because iTerm2 does not center a two-line label. It centers line 1 on the tab, moves it up a fixed 5–6pt, and hangs line 2 below it at 0.8× the size (`PSMYosemiteTabStyle`, `PSMMinimalTabStyle`). The fixed nudge suits iTerm2's 11pt default, so the label sits roughly `0.54 × size − 6.5`pt below the tab's center, and a tab with no task, whose label is one line, sits exactly on it. The tab height cannot correct that: both lines are placed from the center. What the height has to do is reach line 2's bottom with a margin, so the CLI derives it as `2 × (title + subtitle / 2 − 7 + 6)`, each line's height taken as 1.2 × its size; 16pt gives 52, 22pt gives 72. A smaller size is what brings the label nearer the center.

#### `CLI-18b`

Given `--tab-vertical-padding <pt>` (a whole number from 0 to 20, default `0`), `configure` shall add twice that many points to the tab height CLI-18a derives, and leave the recommended font size as it is, in the audit, the write, and the deferred write alike. The plugin passes `tab.vertical_padding` from the user config (CMD-32).

Rationale: the tab is a click target as well as a label. A user who wants larger tabs to click and small text to fit more of the task on line 2 cannot get both from the font size alone, since CLI-18a sizes the tab to the text. The padding is split evenly above and below because both lines are placed from the tab's center, so a symmetric pad leaves the label where CLI-18a puts it.

#### `CLI-18c`

Given `--pane-title-bar on` (default `off`), `configure` shall recommend `ShowPaneTitles = 1` in place of the `0` CLI-18 lists, followed by `ShowPaneTitlesEvenIfOnlyOnePane = 1`, in the audit, the write, and the deferred write alike, and leave every other row as it is. The plugin passes `pane_title_bar` from the user config (CMD-32). Given `off`, `ShowPaneTitlesEvenIfOnlyOnePane` is not audited, since iTerm2 reads it only while `ShowPaneTitles` is on.

Rationale: iTerm2's per-pane title bar carries the pane's close button, its menu, and a lock mark on a locked pane, so a user who closes panes with the mouse needs it, and trades line 2 of the name (CLI-18) for it. The tab label still carries the full two-line name either way. iTerm2 drops the bar from a tab with one pane, which would leave the most common pane with no close button; the second key keeps it there, as `HideTab = 0` keeps the tab bar for a window with one tab.

#### `CLI-18d`

Given `--rich-tabs on` (default `off`), `configure` shall recommend the layout a rich tab (TITLE-08) reads through, in the audit, the write, and the deferred write alike. It shall lead with

| Setting | Key | Type | Want | Why |
|:---|:---|:---|:---:|:---|
| beacon is the default profile | `Default Bookmark Guid` | string | the `beacon` profile's Guid | iTerm2 draws a window's rich tab lines from the profile the window opened with, not from the profile its session runs; a window opened in any other profile shows none of beacon's lines. The `beacon` profile inherits everything else from the profile that was the default before it (§6.6), so the change is the lines and the badge sizing alone |

and shall drop the rows that exist only to fit or render a two-line session name: `DefaultTabBarHeight`, `CompactMinimalTabBarHeight`, `HTMLTabTitles`, `ShowPaneTitles`, and `ShowWindowNameBesideTabs`. `--tab-vertical-padding` (CLI-18b) and `--pane-title-bar` (CLI-18c) have nothing left to act on and shall change nothing. Every other row, and the tab-style substitution, is CLI-18's. The CLI states the Guid itself (`BEACON_PROFILE_GUID`), as `iterm/profile.json.template` declares it, rather than read the plugin's files, and writes it typed `-string`. The plugin passes `tab.rich` from the user config (CMD-32), and the restart and deferred-write helpers carry it across the quit.

Given `--rich-tabs off`, `configure` shall lead instead with the hand-back: `Default Bookmark Guid` shall not name the `beacon` profile, and the write shall set it to the profile `beacon` inherits from (§6.6), found by `Dynamic Profile Parent GUID`, else by `Dynamic Profile Parent Name` among the user's saved profiles. A default the user chose is aligned and left alone, and with no parent found the write changes nothing and names the setting to change by hand, since deleting the key would let iTerm2 pick a default of its own. Rationale: with rich tabs off, `beacon` is only an engaged Claude pane's profile, and it refuses terminal-set titles (TITLE-03), so as the default it opens every pane on a profile where a plain shell can't title itself (§6.5). Turning rich tabs off used to leave it there.

Rationale: a rich tab takes its height from the line layout the profile declares and the font size, so there is no height left to derive; its label is no title, so neither the HTML-titles switch nor a pane's or window's one-line title strip reaches it. What it needs that the session-name label didn't is to be drawn at all, which is the default profile's job.

#### `CLI-19`

When invoked as `beacon-iterm remigrate-profiles [--yes]`, the CLI shall clear iTerm2's `NoSyncMigratedDynamicProfileTagToFlag` preference, so that iTerm2's own dynamic-profile migration runs again on its next launch.

The repair belongs to iTerm2 and this requirement only re-arms it. Through iTerm2 3.6.x a profile was dynamic if it carried the `Dynamic` tag; 3.7.0 reads an `Is Dynamic Profile` key its loader writes instead, and ships a one-shot migration (`ITAddressBookMgr` init, iTerm2 issue 12806) that sets the key on every saved profile carrying a `Dynamic Profile Filename` without it. Where that migration has run without repairing a profile, the gate above is set and it never runs again, so the saved copy goes on holding the Guid its file declares, the loader skips the file and reports the conflict, and the pane keeps a frozen profile while every re-render (CMD-23) succeeds. beacon shall not write the profile list itself: removing or flagging entries in `New Bookmarks` does iTerm2's job for it, destructively, where clearing one boolean asks iTerm2 to do it.

Where the gate is already clear or absent, the CLI shall say the next launch migrates anyway and exit zero, having written nothing.

The write shall land only with iTerm2 **not running**, by CLI-18's orchestration and for its reason: iTerm2 rewrites the plist from memory on quit. With iTerm2 up, the CLI shall confirm the restart on the tty (unless `--yes`), spawn the same detached helper to poll until iTerm2 exits and re-invoke `remigrate-profiles --yes`, and request the quit through Apple Events; finding iTerm2 down, that invocation clears the gate and relaunches, which is when the migration runs.

#### `CLI-20`

When invoked as `beacon-iterm reset-layout`, the CLI shall report every app-wide iTerm2 preference beacon's surfaces render through that currently carries a value, grouped by the surface it reaches and naming what that surface is, and exit non-zero while any is set. Given `--write` it shall clear them, returning each to iTerm2's own built-in default.

The set is **bounded to render inputs**: the tab strip's shape and controls, how the Minimal style paints a tab color (TAB-04), the per-pane title bars and dimming (CLI-18c), and the escape-sequence permissions that can refuse a profile swap (CLI-14). It shall not name a preference that is the user's own configuration rather than an input to a beacon surface: the saved profiles (`New Bookmarks`, `Default Bookmark Guid`), key and mouse bindings, color presets, window arrangements, or the hotkey windows. Everything CLI-18 recommends shall be inside this set, or a reset would leave the machine holding beacon's own settings while reporting a stock baseline, with **one exception**: `Default Bookmark Guid`, which CLI-18d points at the `beacon` profile while rich tabs are on. The reset shall leave it: clearing it would not hand back a stock default, since iTerm2 has no built-in default profile to return to and would promote whichever saved profile it finds first, a choice neither the user nor beacon made. A preference with no value is already at iTerm2's default and shall be left alone, so the count reported is what would change.

The CLI shall **export the whole preferences domain before clearing anything**, and name the file it wrote. The backup covers what the reset does not touch as well as what it does, so one restore returns the machine whatever went wrong. The write shall land only with iTerm2 **not running**, by CLI-18's orchestration and for its reason; the backup rides the same deferral, since a plist exported while iTerm2 is up omits whatever it still holds in memory and is overwritten on quit. It shall never be reached from a hook or a render (§6.6).

Rationale: CLI-18's recommendation is a hand-curated list, and its gaps are invisible from a machine that has the missing settings set for unrelated reasons: every surface reads correctly there and wrongly on a colleague's stock install, which is where the gap is first met and hardest to diagnose. Resetting to iTerm2's defaults and re-applying CLI-18 is what makes a gap visible as a surface that still reads wrong. The audit half answers the same question without changing anything, which is what a user comparing two machines actually needs.

#### `CLI-21`

Every CLI subcommand that writes an escape sequence shall accept `--tty <path>` and write there instead of to its own controlling terminal. The CLI shall refuse a path that is not a character device the invoking user owns. Without the flag the CLI keeps its default: its controlling terminal, then the nearest ancestor process that has one, then stdout.

Rationale: this is how a process outside the pane (the idle sweep, WIP-21) renders to it. The ownership check keeps a recorded value from sending escape sequences to another user's terminal or into a regular file.

#### `CLI-22`

The recommended layout shall converge: every drifted setting is written, and no answer to any prompt leaves one drifted. What the user controls is *when* it lands, never *whether*.

- When invoked as `beacon-iterm configure --defer [--tab-style <style>]`, the CLI shall write every drifted setting without a restart: at once when iTerm2 is not running, otherwise through a detached helper that waits for iTerm2 to quit on its own and then writes them, relaunching nothing. It shall print which settings it queued and the `layout --write --yes --keys …` command that applies them now.
- `configure --write` without `--yes` shall list the drifted settings and ask one question: restart iTerm2 now, or apply them at the next quit. The next quit is the default, and it is also what an unreachable terminal gets.
- A helper already queued shall be reused rather than a second one started, and it shall write only once iTerm2 is no longer running, whatever pid it first waited on.

A setting marked `initial` is a starting value rather than a recommendation to hold: it shall count as aligned once it carries any value, so it is written only while unset. `LeftTabBarWidth` is the one such setting, because dragging the strip's edge is the only way a user sets it, and a converging write would otherwise reset their width on every update. Settings the recommendation doesn't name are never written.

Rationale: users take updates through the freshness nudge, which runs `install` from a slash command with no terminal, so the confirmed write (CLI-18) could not ask and nothing was written. A per-setting yes/no let every user's layout drift somewhere different, which is the opposite of a recommendation. Waiting for a quit the user makes is the one way to write an app-wide preference without closing their sessions: iTerm2 rewrites its preferences from memory on quit, so a write while it runs is lost. The helper checks iTerm2's pid every few seconds rather than asking iTerm2 over Apple Events, because it may wait for days. It lives only as long as the login session, so a logout before the quit drops it and the next `install` queues it again.

### 4.3 Badge area (BADGE)

The badge carries **just `<project>`** as its text: the most compact signal possible, visible in the corner of every pane regardless of profile. Project value is PROV-01 (e.g. `acme/widgets`).

Beyond text, the badge carries one additional signal: **color, driven by `status`** (BADGE-09). This is the main surface for many-window awareness: the badge is the only beacon-painted element large enough to read in Mission Control / Exposé. Branch and richer context are surfaced in the status panel (STATUS-06) instead.

The whole section is gated on **engagement** (BADGE-14): a pane that has never been the subject of a beacon-aware action shows no badge at all, so a freshly-opened terminal looks like an unmanaged terminal. All requirements below describing badge painting, color, and text apply only once the pane has engaged.

```mermaid
%%{ init: { 'look': 'handDrawn' } }%%
flowchart LR
    PROMPT([shell prompt redraws])
    PROMPT --> PRECMD[shell precmd hook]
    PRECMD --> RESOLVE[resolve project from cwd via PROV chain]
    RESOLVE --> UV[beacon-iterm uservar beacon_project value]
    UV --> ITERM[iTerm2 user var store]
    SOURCE([shell sources beacon.zsh once])
    SOURCE --> BFMT[beacon-iterm badge-format template]
    BFMT --> FMT[iTerm2 per-session badge format string]
    ITERM --> EVAL[iTerm2 re-evaluates badge format whenever the var changes]
    FMT --> EVAL
    EVAL --> BADGE[Badge overlay rendered in pane corner]
```

#### `BADGE-01`

The plugin distribution shall include a sourceable shell integration (`shell/beacon.zsh`) that the user adds to `.zshrc`.

#### `BADGE-02`

The plugin shall be the sole writer of `beacon_project`. The shell integration shall publish no user var at all (§6.5); the badge text follows intentional signals (user overrides via `set project`, SessionStart anchor via HOOK-08) rather than the user's current working directory.

#### `BADGE-03`

The shell integration shall set the iTerm2 badge format on source so the badge renders the project and task user-vars. The format string is an implementation detail; the user-observable contract is "the badge text reflects the resolved project value, followed by the resolved task value when present" (BADGE-02 + BADGE-04). The task slot is self-collapsing: when no task is resolved (RES-04), the badge shows project alone.

#### `BADGE-04`

When the project provider chain finds no marker, the plugin, as the sole writer of `beacon_project` (BADGE-02) in its anchor publish, shall use the PROV-06 pwd fallback (e.g. `~/src`) so the badge always carries useful spatial context, never empty.

#### `BADGE-05`

The plugin shall derive the badge's project with the same project-root walk as PROV-05, so `beacon_project` matches the provider chain's notion of project. (The shell integration mirrors the same walk for the window title it owns, but does not write `beacon_project`; see BADGE-02.)

#### `BADGE-06`

The shell integration shall be idempotent: sourcing it twice in the same shell shall not duplicate hooks or output.

#### `BADGE-07`

`install` (CMD-08) shall drop a `beacon` wrapper at `~/.local/bin/beacon` (or a user-supplied directory via `--dir`) so `beacon <subcommand>` works as an interactive command on PATH and so tab completion (loaded as `_beacon`) attaches to the right command name. The wrapper hardcodes a path to the source script at install time and is the single mechanism by which `beacon` appears on PATH; the shell integration does not define a `beacon` alias. Plugin upgrades do not auto-refresh the wrapper; see CMD-13 and Architecture Rule 11.

**BADGE-08 (retired).** The shell integration exposed `_beacon_resolve_url()` as a redefinable PROV-07 override. Its only consumer was the deliverable suffix on the status bar's project chip; with that chip carrying the project's name (and since 3.0, gone with the status bar, §4.4), the shell resolves no URL at all, so the hook had nothing left to influence: a redefinition would have been a silent no-op. URL resolution now lives solely in the plugin (`resolve_url`), which the status lines and `copy-url` (CMD-14) read.

#### `BADGE-09`

The plugin shall map `activity` to a logical color state, which drives both the tab color (TAB-01) and the badge color when the badge is enabled:

| Activity | Color state | Semantics |
|:---|:---|:---|
| `idle` | `idle` | Nothing is happening: a neutral **gray** at rest |
| `background` | `idle` | Nothing needs the user while background work runs (HOOK-02a): **gray** |
| `working` | `working` | Claude is processing; don't interrupt: **orange** |
| `blocked` | `blocked` | Claude needs the user (highest attention): **red** |
| `error` | `blocked` | The turn stopped on an API error and waits on the user (HOOK-16): **red** |

Three states, because the color answers one question (does this session need me right now?) and answers it the same way in every pane, whatever the session has declared about itself. A **mode does not reach this mapping**: it is legible from another tab as its glyph (TITLE-06) and, once focused, as the status panel's ribbon (STATUS-09). Until 2.5.0 a mode owned a hue here too, which spent the one always-painted channel on the axis that varies least (~4% of rendered states) and left nothing for the one that varies most.

Green is deliberately **not** among the activity colors: `idle` is a neutral gray, so a fresh session has a known, calm default before its first turn, and green stays the "go / good" hue `release` owns (THEME-02). The mapping `state → hex` lives in implementation, not this spec, so the palette can be tuned without amending requirements. Logical names (`idle` / `working` / `blocked`) are the contract.

#### `BADGE-09a`

Two conditions take precedence over the BADGE-09 mapping: the `pending-attention` marker (HOOK-03b) forces the `blocked` state, sticky over the activity value, so a stray PostToolUse from an earlier tool cannot repaint the tab `working` while a prompt is still open; and a held review (CMD-33) forces it too, since the session is waiting on the user while its activity reads `background`. Otherwise BADGE-09 applies.

**BADGE-09b (retired).** A planning session took a fourth color state ahead of both BADGE-09 and BADGE-09a, with the displaced attention signal moving to a tab glyph. Colour is the only pre-attentive channel, so spending it on an axis that is not urgency costs the one signal that has to be readable across every tab at once, and it took a second mechanism (the retired TITLE-07) to buy back what it displaced. The permission axis now paints no terminal surface (PERM-02).

There is no mode clause here any more. A mode used to outrank both the marker and the activity, which is precisely how a moded session came to be unable to report that it was blocked on the user.

**BADGE-10 (retired).** A paused session took a dedicated de-emphasized badge/tab color, distinct from `idle` / `working` / `blocked`. Every mode did. That is what left the tab color unable to answer whether a moded session needed the user (BADGE-09a). A paused session is now distinguishable by its `⏸` glyph on the same tab (TITLE-06) and the status panel's ribbon once focused (STATUS-09), while the color reports activity like every other session's.

#### `BADGE-11`

No mode decorates the **badge text**: it is the raw `project` (and task, BADGE-03), or a caller's text in place of both (BADGE-16). A mode's marks live on their own surfaces, the tab glyph (TITLE-06) and the status panel's ribbon (STATUS-09), so the badge text never has to add, and later strip, a marker. The same holds for the sessions view: a row or card shows the mode's glyph in its own slot (WIP-12, WIP-17), never spliced into the project name.

#### `BADGE-12`

When the resolved `project` value changes between render passes, whether driven by `set project` / `clear project` (OVR-01 / OVR-03), or by any provider re-evaluation, the plugin shall republish `beacon_project` so the badge text tracks the value reported by `show` (CMD-01). Provider re-evaluation runs against the SessionStart anchor cwd (HOOK-08), not Claude's live subprocess cwd, so per BADGE-02 the badge text never follows a mid-turn `cd` into another project; only an override or a narrowing of the anchored project's own identity changes it. Rationale: HOOK-08 paints `beacon_project` once at SessionStart; without BADGE-12, subsequent overrides land in state and `show` reports them but the iTerm badge silently keeps the SessionStart value, diverging from `show`.

#### `BADGE-13`

The plugin shall render the badge such that it remains legible when the pane is shrunk to Mission Control / Exposé thumbnail size while not occluding the terminal content beneath it at normal zoom. The plugin shall achieve this through sizing constraints on the badge's bounding box; the specific height and width fractions are tunable in implementation. The badge color itself is opaque, because the color reaches the badge by the same OSC that carries every other state color (CLI-10) and that control carries no alpha: a transparent badge would have to be written through the profile instead, splitting one color across two writers that could disagree.

#### `BADGE-14`

While no beacon-aware action has occurred in a pane, the plugin shall leave the badge unpainted in that pane. A beacon-aware action is any of: a Claude Code hook invocation, a beacon slash command, or a direct `beacon` CLI invocation in that pane. When `beacon clear` is invoked, the plugin shall return the badge to its unpainted state, requiring a subsequent beacon-aware action to re-engage.

#### `BADGE-15`

The pane badge shall be **opt-in and off by default**. The tab carries the identity: its color is the activity state (RENDER-04), its glyph is the mode (TITLE-06), and its two-line label is `project` over `task` (TITLE-05), so painting the badge with the same `project`/`task` is redundant in a tabs workflow. All badge machinery is retained (`BADGE_FORMAT`, the `COLOR_PALETTE`, the `badge-color` / `badge-format` CLI verbs, the profile's `Badge Text`); `"badge": "on"` in `~/.config/beacon/config.json` re-enables it. The toggle is gated at both paint sites: the profile's `Badge Text` (always empty) and the plugin's `apply` (which skips both `badge-format` and `badge-color` when off, while the tab color stays unconditional). Read once per `apply`. The toggle governs the `project` / `task` text only: a caller's badge (BADGE-16) shows with it off.

#### `BADGE-16`

When a caller invokes `badge <text> [--color <hex>]`, the plugin shall persist `<text>`, made one line and stripped of control characters, with the optional 6-digit hex color, as per-session state (`badge`), and re-render. While it is set, the badge shall show that text verbatim in place of the BADGE-03 `project` / `task` format, whatever the BADGE-15 toggle, in the named color, or in the at-rest gray of BADGE-09 when none was named. A caller's badge is a label rather than a status, so its color holds still: the activity is the tab's to report (RENDER-04). `badge --clear` shall remove it, returning the badge to what BADGE-15 says. The plugin shall render the text literally, escaping what iTerm2's interpolated-string syntax would otherwise read as a variable reference. Like every OSC override the badge carries, the format is re-emitted after a profile swap (RENDER-07). `clear` and SessionEnd disengagement (BADGE-14, HOOK-09) drop it.

Rationale: another tool (a plugin that switches what a session is configured with, say) wants a corner of the pane that outlives a mode change. Writing the badge OSC itself would last only until beacon's next profile swap wiped it (§6.10), or until an opted-in badge render overwrote it, so the text has to live in the state beacon renders from.

### 4.4 Status bar area (STATUS-BAR, retired in 3.0)

beacon 2.x laid out an iTerm2 status bar in its base profile: a project chip, the branch in one of four colors by sync state, the local path, and two action buttons (`↖ web`, `↗ code`) that read the pane's directory from a per-pane handoff file. 3.0 retires it. Inside Claude Code the status panel (STATUS-06) carries the same context and both actions, beside the session's own state, in any terminal; outside it, a plain shell pane keeps its tab and window title (TITLE-01).

**STATUS-BAR-01, 02, 03, 05, 06, 07, 08, 09 (retired).** The status bar's profile activation, its fixed layout and spring, the hybrid branch slots (#20), the local-path chip, the profile isolation, the configurable `code` and `web` buttons, and their `statusbar.buttons.<name>` block. What outlives them: the branch's sync-state colors are the status panel's (THEME-03), the button commands are `buttons.<name>.cmd` with the same tokens (STATUS-08), and the profile isolation STATUS-BAR-06 asserted holds for the one beacon profile (RENDER-07, §6.6).

### 4.5 Render orchestration (RENDER)

These requirements describe **when** the plugin invokes the CLI and **with what** arguments. The CLI's contract is in §4.2.

#### `RENDER-01`

Re-rendering the same resolved state shall produce the same sequence of CLI invocations (idempotent).

#### `RENDER-02`

After any signal change (hook, override, clear, pause, resume), the plugin shall re-render.

#### `RENDER-03`

The plugin shall write a snapshot of the last-rendered resolved state including provenance, for debugging.

#### `RENDER-04`

On every render the plugin shall set the tab color (and the badge color when the badge is enabled) to the resolved color state's hex via OSC: `tab-color` (CLI-11) and `badge-color` (CLI-10). This is always a pure OSC overlay on the base `beacon` profile; a color change never swaps a profile, and neither does a mode change or a block. The only swap is engagement's (RENDER-07).

The emission is deliberately **not** gated on the last-rendered snapshot the way the identity user vars are, because the color is session OSC state beacon does not own exclusively: `SetProfile=` wipes it (§6.10). A snapshot gate cannot see a wipe beacon did not cause, so it suppresses the one repaint that would recover the tab and strands it unpainted for the rest of the session.

**RENDER-05 (retired).** A mode whose second cue lived on the pane owned a dedicated dynamic profile (`beacon-pause`, `beacon-release`, `beacon-done`), each identical to the base but for a background color and a faint watermark no OSC could set, and the render swapped the pane into it on entering the mode and back on leaving. 3.0 moves that cue to the status panel's ribbon (STATUS-09). The swap was the one mode surface only iTerm2 could draw, and it reached exactly as far as the ribbon does: the focused pane. The ribbon renders in any terminal Claude Code runs in, carries the mode's note where the background carried none, and leaves the user's own background alone in every mode. With no mode profile left, the mode → profile / background / watermark mapping, the watermark assets, and the swap on a mode transition all went with it; `MODE_SPECS` keeps the glyph, footer label and ribbon hue (STATE-13).

#### `RENDER-07`

The plugin shall render every engaged pane in the base `beacon` dynamic profile (§6.6), swapping into it on the first render and whenever the last-rendered snapshot records any other profile. That second case is what moves a pane a 2.x install left in `beacon-dev` or a mode profile onto `beacon` at its next render, with no step of the user's.

Because `SetProfile=` wipes the session's OSC overrides for the keys it sets (§6.10) and resets the session name to the target profile's `Name`, after the swap the plugin shall re-emit the badge format (a caller's text when one is set, BADGE-16), the `beacon_project` / `beacon_task` user vars, the tab color for the current activity, and the session name (TITLE-04). Nothing else swaps: movement among the activity values stays OSC-only per RENDER-04, and a mode change paints only the tab glyph (TITLE-06) and the status panel (STATUS-09).

While `tab.rich` is on (TITLE-08) the plugin shall swap nothing: `beacon` is the default profile (CLI-18d), so a pane opens in it, and a runtime switch could not reach rich tab content anyway, which iTerm2 draws from the profile the window opened with. With no swap there is nothing to re-emit, so the badge format goes out on a change alone. Turning `tab.rich` off makes the next render swap again, since the snapshot a rich render writes records no profile.

#### `RENDER-06`

The `beacon` dynamic profile shall leave iTerm2's own alerting (Notification Center delivery, `BM Growl`, and escape-sequence alerts, `Send Terminal Generated Alerts`) to the parent profile by default, writing neither key. When the user config sets `iterm_notifications` (CMD-32), the plugin shall write that boolean to both keys in the profile. Rationale: the tab color already reports the permission and idle prompts those alerts announce (BADGE-09), and some users find a second signal redundant while others rely on it to reach them outside iTerm2. Which is right depends on the user, so the default is the user's own profile and turning them off is one command.

#### `RENDER-06b`

When iTerm2 is present, Claude Code's OSC 7501 program status reports shall follow the tab look (TAB-05): on for `modern`, off for `legacy`. iTerm2 3.7.5 and later answers Claude Code's probe for the protocol and paints each report on the tab: a status dot that no iTerm2 setting hides, and the status color across the tab subtitle, which on a beacon tab is the task line (TITLE-05). The switch is `CLAUDE_CODE_DISABLE_TERMINAL_TITLE` in the `env` block of the user's `~/.claude/settings.json`, set to `"1"` for `legacy` and unset for `modern`; it is the only switch Claude Code reads for these reports. It also stops Claude's title OSC, which the beacon profiles already ignore (TITLE-05). Claude Code applies the user settings' `env` block before it probes the terminal, so a change takes effect at the next launch.

`install` (CMD-08) shall bring the setting in line with the look under STATUS-01's wiring rules: it touches that one key, leaves a value it would have to change alone and names the `config tab.look` command that settles it, and leaves an unreadable `settings.json` or a non-object `env` alone, naming the change to make by hand. `config tab.look <look>` (CMD-32) is the user choosing, so it shall set or remove the key whatever it held, removing an `env` block the removal empties. Both write only on the iTerm2 path, and `doctor` reports a setting that disagrees with the look (DIAG-05). While `tab.rich` is on, RENDER-06c takes the place of this requirement's `install` and `doctor` halves.

#### `RENDER-06c`

While `tab.rich` is on (TITLE-08) and iTerm2 is present, `install` (CMD-08) and `doctor` (DIAG-05) shall report whether Claude Code's OSC 7501 program status reports are on, reading `CLAUDE_CODE_DISABLE_TERMINAL_TITLE` in the `env` block of Claude Code's user settings (`~/.claude/settings.json`). Where it is set, each shall warn that the rich task line loses Claude's status color and name the change to make: remove the key, or `config tab.look modern`. Neither shall write the file. An unreadable `settings.json` or a non-object `env` shall be reported the same way, as the reason the check could not be made.

Rationale: iTerm2 keeps each report as the session's status color, which rich line 2 takes (`statusColor`), beside a status dot no iTerm2 setting hides. A rich tab wants the reports whatever `tab.look` says, but the key is the user's: the legacy look sets it, and a user can set it for reasons of their own (it also stops Claude's title OSC). So the rich path reports what it costs and how to undo it rather than overriding a look the user chose.

### 4.6 Tab color (TAB)

The tab color is beacon's primary signal-coloring surface, and with the badge off by default (BADGE-15) usually its only one. It matters more than its size suggests: with many tabs open only one pane is on screen, so the strip is where a session reaches a user who is looking somewhere else.

That scarcity is why the tab's two slots are split by axis, color for `activity` and the label's leading glyph for `mode` (§4.1, TITLE-06), and why a third axis takes neither (PERM-02). The badge, when enabled, mirrors the color on the per-pane scope; the two share one logical state and one hex palette, so there is no second source of truth.

#### `TAB-01`

The tab color shall be the logical color state of BADGE-09 (`idle` / `working` / `blocked` → palette hex, painted in the look TAB-05 selects: TAB-04's weighted hue under `legacy`, the modern fill under `modern`) and nothing else: no mode reaches it, and neither does the permission axis (PERM-02). It is delivered by `tab-color` (CLI-11) as an OSC write on every render, alongside the badge color when the badge is enabled (RENDER-04), which takes the *unweighted* hue, being small and sitting over terminal output.

#### `TAB-02`

When the resolved session is cleared (CMD-06 reset, or `beacon-iterm clear`), the tab color shall revert to `default` so the user's profile colors take over again.

#### `TAB-04`

Under the `legacy` tab look (TAB-05), the tab shall paint each color state's canonical hue (THEME-02) under a **per-state area weight**, because it is the one surface that fills a large area with a state color: iTerm2's Minimal style (pinned by CLI-18) uses the color as the tab's entire background rather than a tint, and a left strip makes each tab tall. Every other surface takes the hue at full strength; a weight tuned for a full-bleed tab erases a 10px dashboard dot. The weight preserves hue and saturation and scales only value, so a weighted state is the same color with less light behind it. The `state → weight` table lives in implementation (`TAB_MUTE`), like the palette itself.

The weights are kept **per iTerm2 tab style**, chosen by `tab.style` in the user config (`minimal`, the default, `compact`, or `regular`), because the styles composite a tab color differently. Regular on macOS 26 draws each tab as a pill and blends its color the way Compact does, so the two share weights. Minimal draws an unselected tab's color over the strip at partial strength. Compact blends it 60% of the way to mid-gray, a fixed amount with no setting (`PSMYosemiteTabStyle`), so the strip already recedes before beacon weights anything, and the Minimal weights stacked on that blend read as washed out. An unknown `tab.style` shall be recorded to the error log (`config.tab.style`) and paint the default style's weights.

The weight is **per state, not one global factor**, and tracks how often a state is on screen: `working` and `idle` are most of every strip and recede furthest; `blocked` is rare and is the whole reason the channel exists, so it keeps nearly all of its voice.

Rationale: what the channel needs is not to be quieter, it is *contrast between* states. Under Minimal at full strength the loudness ladder ran backwards: `working` orange measured 8.37 contrast against the tab ground where `blocked` red measured 4.54, so the state meaning "carry on" out-shouted the one meaning "stop and look", and a strip of them was painful to read. Dimming everything uniformly fixed the pain and flattened the signal with it: with every row equally muted, the one session that wants the user stopped standing out from the several that don't. Weighting by frequency restores the ladder. Luminance contrast is deliberately **not** the target: red is intrinsically dark, so making it top a luminance ladder means making it brighter pink; red stands out by hue, not brightness.

#### `TAB-05`

The tab shall paint one of two looks, chosen by `tab.look` in the user config: `modern`, the default, or `legacy`. Under `legacy`, Claude Code's status reports are off (RENDER-06b) and the tab paints TAB-04. Under `modern`, the reports are on, so iTerm2 3.7.5+ draws Claude's status on the tab as a dot and as the color of the task line, and the tab shall paint a fixed dark fill per color state for that text to read on. Each fill is the Dracula background tinted toward the hue iTerm2 draws the matching status in (`working` toward working's orange, `blocked` toward waiting's blue, `idle` untinted), dark enough that every status color clears 3.3:1 against it and white clears 11:1. The `state → fill` table lives in implementation (`MODERN_TAB_FILL`), and no TAB-04 weight applies to it. The badge and the sessions view keep THEME-02's palette under either look. While `tab.rich` is on (TITLE-08) the tab shall paint the modern fill whatever `tab.look` says, since its task line is drawn in Claude's status color (RENDER-06c).

Rationale: with the reports on, the status text carries the hue, so a fill in the same family at low strength reads as one signal where TAB-04's fills read as two competing ones. The modern look also has what TAB-04 lacks: Claude's `done` stays green until the user types, which tells a finished turn they haven't looked at from one they have, and a failed turn shows as `error`. Its known gap is a parked session, which still shows Claude's green dot.

#### `TAB-03`

beacon shall not infer or guarantee the per-pane semantics of tab color: iTerm2 binds tab color to the *tab*, not the pane, so multi-pane tabs will show the most-recent painter. The intended workflow is one Claude session per tab; users who split panes within a tab accept that the tab color reflects whichever pane painted last. This is a workflow constraint, not a bug to engineer around.

### 4.7 Color theme (THEME)

beacon's visible color values are drawn from the [Dracula palette](https://draculatheme.com/contribute). One palette across all surfaces (badge color, tab color, the status panel's text, the docs-site favicon) keeps a glance across many panes coherent and the project's visual identity unified.

The activity color (BADGE-09) uses **neutral gray / orange / red** for at-rest / working / blocked, and that is the whole of what beacon paints as an *activity* color. A mode is signalled by shape instead, its tab glyph (TITLE-06), and by the status panel's ribbon (STATUS-09), whose hues are dark grounds for text rather than signals, so no mode competes for an activity hue. **Green** is the "go / good" hue and is reserved for what a session has delivered (STATUS-03), so no branch color claims it; **pink** and **cyan** are the status panel's two action hues; the branch reads by sync state in cyan / yellow / orange, with the repo's default branch taking the de-emphasized slate whatever its state (THEME-03).

#### `THEME-01`

Visible color values that beacon paints (tab and badge color via BADGE-09 / TAB-01, the status panel's text via STATUS-06, the mode ribbons via STATUS-09) shall be drawn from the Dracula palette, with one deliberate exception: `idle` uses a palette-neutral gray so at-rest recedes rather than signals, since Dracula has no true neutral gray (its `comment` is bluish). Each hue shall serve a single semantic role across surfaces: colors that signal state shall not be reused as decorative identity, and the action-affordance hue (pink) shall not overlap with state hues. Hex values are tunable in one place per surface (`COLOR_PALETTE` in the plugin script for tab/badge, `MODE_SPECS` for the ribbon hues, the status panel's hooks module for its text); call sites speak in logical names so the palette can be retuned without touching call sites.

#### `THEME-02`

The plugin shall render each color state in the Dracula hex named for it below, and shall paint the tab that hex at the weight beside it (TAB-04):

| State          | Hex       | Tab       | Weight | Name          | When                                                               |
|:---------------|:----------|:----------|-------:|:--------------|:-------------------------------------------------------------------|
| `idle`        | `#8b8fa0` | `#40424a` | 0.46   | neutral gray  | `activity = idle`: at rest, the calm default (BADGE-09); `activity = background` (HOOK-02a) |
| `working`         | `#ffb86c` | `#856038` | 0.52   | orange        | `activity = working`: UserPromptSubmit, Pre/PostToolUse           |
| `blocked`      | `#ff5555` | `#e64c4c` | 0.90   | red           | `activity = blocked`: permission or idle prompt, or `pending-attention` (BADGE-09a); `activity = error` (HOOK-16) |

The **Hex** column is what every surface but the tab paints, and the one a hue means; the **Tab** column is that hue under its area weight, derived rather than a second palette to keep in step.

No mode among them. A mode is signalled by **shape**, its tab glyph (TITLE-06), and in the focused pane by the status panel's ribbon (STATUS-09), which is what frees the color to mean one thing everywhere.

#### `THEME-02a`

The plugin shall draw each mode's ribbon (STATUS-09) on the `band` hue named for it below, with the ribbon's text in `#f8f8f2` (Dracula `foreground`, `RIBBON_TEXT`) and the ` · ` before its note in `#bfbfd0` (`RIBBON_HINT`), and shall show the label beside it in Claude Code's footer:

| Mode | Band | Label | Text | Hint | Reads as |
|:---|:---|:---|---:|---:|:---|
| `pause` | `#44385f` muted purple | `paused` | 9.97:1 | 5.86:1 | set aside |
| `pause`, set by the idle sweep (STATE-16) | `#383b4c` slate | `inactive` | 10.38:1 | 6.10:1 | left, not set aside |
| `release` | `#2a3a63` "launch-sky" navy | `releasing` | 10.46:1 | 6.15:1 | a launch in flight |
| `retro` | none | `retro` | | | its glyph is its mark |
| `done` | `#121117` black "powered off" | `done` | 17.62:1 | 10.35:1 | lights out |

Both foregrounds shall reach WCAG AA (4.5:1) on every band, as THEME-04 asks of every other text color beacon draws; the ribbon sits on its own ground rather than the terminal's, so it is measured there. The table's ratios are that measure, and `test_the_mode_ribbon_meets_wcag_aa` reads the two foregrounds out of the hooks module so the check and the drawing cannot drift. Every band is dark, so one light foreground serves all of them and the ribbon reads the same on a light terminal theme.

All are tunable in one place, the `MODE_SPECS` table. The hues descend from the pane backgrounds 2.x painted (RENDER-05, retired), lifted so a single row of text reads against them.

**THEME-02b (retired).** Every pane watermark was painted in one slate, `#c8cee0`, baked into the generated assets so the marks read as one drawn family. 3.0 paints no watermark (RENDER-05, retired), so the slate and the generator that baked it went with them.

#### `THEME-03`

The status panel's own colors (STATUS-06) map purpose to Dracula hex. Two roles: the editor and project page buttons each take an action hue (the `/clear` button takes the ribbon's text color instead, STATUS-10), and the branch reads by its sync state (#20), the repo's default branch receding whatever its state:

| Color                      | Hex       | Role                                 |
|:---------------------------|:----------|:-------------------------------------|
| `WEB_HUE`                  | `#8be9fd` | cyan: the forge button               |
| `CODE_HUE`                 | `#ff79c6` | pink: the editor button              |
| `BRANCH_HUE.default`       | `#8d98c4` | slate: the repo's default branch, de-emphasized |
| `BRANCH_HUE.clean`         | `#8be9fd` | cyan: feature branch, synced         |
| `BRANCH_HUE.diverged`      | `#f1fa8c` | yellow: feature branch, ahead/behind |
| `BRANCH_HUE.untracked`     | `#ffb86c` | orange: feature branch, no upstream  |

The names are the constants in `hooks/status-panel.tsx`; the hex values above are authoritative. The slate is Dracula's `comment` (`#6272a4`) lifted to clear THEME-04. These were the iTerm2 status bar's chip colors until 3.0 (§4.4), carried to the band unchanged.

#### `THEME-04`

Every text color beacon draws on the pane's ground (the status lines' SGR roles and the status panel's own colors, in Claude Code's band above the prompt) shall reach a WCAG AA contrast of 4.5:1 against Dracula's background, `#282a36`. A faint (SGR 2, `dimColor`) role is measured at the 50% blend into the background that iTerm2 draws it at by default, and text drawn on a fill is measured against that fill.

Rationale: these are small, dense, monospace labels read at a glance, which is the case the AA threshold exists for, not the large-text 3:1 exception. A role that can't reach the threshold as a 16-color code takes a fixed 256-color shade instead (the waiting gray, `38;5;247`; the mode note, `38;5;141`): bright black (90) and the dimmed hues are drawn near 3:1 by the dark themes beacon is built against, so the theme deciding the shade, which is why the status line speaks ANSI at all, is what fails the reader there.

### 4.8 Session name (TITLE)

The iTerm2 **session name** carries the session's identity (`project` over `task`), so the tab keeps its project context when Claude Code's `/rename` (or auto-title) would otherwise replace it. Its reach is the **tab strip**: the two-line label is drawn on every tab at once, which is what makes it one of the three always-visible surfaces (§4.1).

The same string is also the OS window title, but under the Minimal tab style CLI-18 pins, that title is not drawn in the window frame and reaches neither Mission Control nor ⌘-Tab; the Dock's right-click menu shows it, for the current tab only. So the window title is a by-product of this requirement rather than a reason for it, and line 1 is shaped for the strip's width.

The mechanism resolves the OSC-contention problem recorded historically in §8: rather than trying to out-write Claude's title OSC (beacon is structurally never the last writer), beacon removes OSC from the title's priority chain and supplies the title from a channel Claude can't touch: the iTerm2 *session name*, set out-of-band via Apple Events.

iTerm2 3.7.10 offers a second channel, **rich tab content**: lines a profile declares, each an interpolated string drawn on the tab, which sidesteps the title contention entirely. beacon draws its label that way when the user turns `tab.rich` on (TITLE-08). TITLE-01 through TITLE-06a describe the session-name label, which remains the default, and each notes where the rich path differs.

#### `TITLE-01`

While a Claude session is engaged on an iTerm2 profile, beacon shall set the session name so the tab label reads `project` over `task` (two lines, TITLE-05) and the single-line OS window title shows `project`. The title shall persist across Claude Code renders (including a `/rename` or an auto-generated title) for the lifetime of the session. A plain shell titles itself (§6.5) with OSC 0, in any terminal that honors it: the declared mode's glyph, the project (an override, else the project the cwd is in, else the abbreviated cwd, so it is never blank), and the task override when one is set. It never sets the iTerm2 session name. While `tab.rich` is on, the plugin shall set no session name either: it publishes TITLE-08's vars instead, and rich line 1 falls back to the terminal-set title.

#### `TITLE-02`

The window title shall be sourced from the iTerm2 **session name**, *not* the profile name: the `beacon` profile sets `Title Components` to the session-name component alone (no job / working-dir / tty, which would surface the long `node …/mcp-remote …` command line of a Claude session), and the session name holds the interpolated two-line title template `<b>\(user.beacon_title_prefix)\(user.beacon_project)</b>\(user.beacon_task_nl)` (TITLE-04 / TITLE-05) on an engaged Claude pane. The dynamic profile's own `Name` on disk (the switch key `set-profile` matches, §6.6) is unchanged, so profile switching keeps working. iTerm2 does, however, implement the AppleScript session `name` as a **session-scoped override of that session's copy of the profile `Name` key**, so on an engaged pane the session's effective profile name *is* the title template; §6.10 caveat 7 records what that costs. While `tab.rich` is on, the profile leaves `Title Components` to its parent (§6.6), and the window title is whatever the user's profile and Claude Code make it.

#### `TITLE-03`

The `beacon` profile shall disable iTerm2's honoring of terminal-set titles (`Allow Title Setting: false`), so Claude Code's title OSC is ignored and the composed session-name title wins. Because that also blocks beacon's own OSC, beacon shall set the session name out-of-band via Apple Events (`beacon-iterm set-name <session-id> <name>`, CLI-15), targeting the session by its iTerm2 GUID (the same handle as focus, FOCUS-02). Sessions with no addressable GUID (non-iTerm terminals, the synthesized `claude-session:` seed) get no window title and this is not an error. While `tab.rich` is on, the profile leaves `Allow Title Setting` to its parent (§6.6): the label is no title, so Claude Code's title OSC has nothing to overwrite.

#### `TITLE-04`

The session name shall be the interpolated two-line title template (`TITLE_FORMAT`, TITLE-05), distinct from the badge template (`BADGE_FORMAT`, BADGE-01) so the two-line tab label and the single-line badge format independently; iTerm2 re-evaluates it as the `beacon_project` / `beacon_task_nl` / `beacon_title_prefix` user vars change, so beacon sets it on the first render and whenever a profile swap resets the name (RENDER-07), and never per hook, for the NFR-performance reason (§5.1). The plugin is the name's only writer: the shell titles itself with OSC 0 (TITLE-01), which the engaged `beacon` profile refuses (TITLE-03), so nothing races an engaged pane's name. Through 3.1 the shell also set the name at startup, which took an engagement marker to defer to, a `CLAUDECODE` gate, and a first-turn re-assertion to repair the race that remained; all three went with the write.

**Disengagement returns the pane** (HOOK-09, `beacon clear`): at SessionStart the plugin records the profile the pane opened with (`ITERM_PROFILE`, unless it is `beacon`), and disengagement switches back to it. Switching back is what lets the shell's title show again: while `Allow Title Setting` is off, iTerm2 drops a terminal-set title before any variable a name could read, so a pane left on `beacon` could never show it. A switch keeps the session name (iTerm2's `SetProfile` preserves it), so disengagement also names the pane, with or without a profile recorded: `\(terminalWindowName? == null ? path : terminalWindowName?)`, the title the terminal last set (the shell's, §6.5), else the directory iTerm2 tracks on its own, so it is never empty. It is an expression rather than a fixed name because iTerm2 shows whichever of a set name and a terminal-set title came last, and the name arrives by Apple Event, unordered against the shell's next prompt. The handback precedes blanking the user vars: they are everything `TITLE_FORMAT` interpolates, so a pane stranded on the managed name with them blank renders an empty tab. While `tab.rich` is on, the plugin sets no session name and switches no profile, and TITLE-08's line-1 expression hands the label back.

#### `TITLE-05`

The session name shall render as a **two-line tab label** (`project` on line 1, the task on an indented line 2) via `TITLE_FORMAT = <b>\(user.beacon_title_prefix)\(user.beacon_project)</b>\(user.beacon_task_nl)`, where `beacon_task_nl` carries a leading newline + two-space indent when a task is set and `""` when absent (so line 2 self-collapses), `beacon_title_prefix` leads line 1 with the declared mode's glyph, or a space when there is no mode (TITLE-06). Line 1 therefore carries what answers *which session is this* (mode and project), leaving line 2 for the unit of work alone. Line 2 rides in the session name rather than the profile's `Subtitle` key, iTerm2's own slot for a second line, because iTerm2 puts Claude Code's status word (RENDER-06b) at the front of the subtitle. That word repeats what the tab's dot and color already say, and since it leads the line, an indent lands after it rather than at the line start, so line 2 can't sit under line 1. Turning the status prefix off in iTerm2 also takes the status color off the line, which the modern look (TAB-05) relies on. iTerm2's single-line OS window title shows line 1 (`project`, with the mode glyph when one is set) alone. Under the Minimal style CLI-18 pins, that title is not drawn in the window frame and does not reach Mission Control or ⌘-Tab; the Dock's right-click menu is the one place it surfaces, for the current tab only. Line 1 is therefore shaped for the **tab strip**, which is what makes a compact mark rather than a word the right lead (TITLE-06). The project is wrapped in `<b>` as the one sparing HTML accent so the identity reads as the title; this needs iTerm2's HTML tab titles (`HTMLTabTitles`, recommended by CLI-18); without it the `<b>` renders literally, so the accent is advisory, not required. The two-line label wants a taller tab bar (CLI-18).

#### `TITLE-05a`

While the declared mode is stood down (STATE-15) and carries a note, line 2 of the session name shall carry **the note in place of the task**. The substitution is presentation-only and reversible: it is resolved from `mode` at resolve time, like STATE-12, not by deleting any `task` override, so leaving the mode restores the task.

Rationale: the note's other home is the status panel's ribbon (STATUS-09), which exists only in the **focused** pane, the same weakness that makes the glyph, and not the ribbon, the mode's cross-tab surface (TITLE-06). So a note describing why a session is parked was reaching only the pane the user was already looking at. Line 2 is the slot that fixes it, and a stood-down session has no live task to displace: `pause` is not working, and `done` blanks the slot outright (STATE-12), so it is empty in exactly the sessions that carry a note. An active phase (`release`, `retro`) keeps its task there, because the task is changing every turn and is the more useful of the two.

This does not reopen line 1 or the badge. The note stays off line 1, which the tab shares with the single-line window title (TITLE-06), and off the badge, which overlays terminal output and carries no free text (BADGE-11).

#### `TITLE-05b`

Line 2 of the session name shall render **markdown emphasis** (`**bold**` / `__bold__` bold, `*italic*` / `_italic_` italic) and shall render everything else it carries as the characters typed, so that emphasis is the only markup in the line. A delimiter opens and closes on a non-space, and the `_` forms need a non-word character on either side as well, so `beacon_task_nl` is not three-quarters italic and `2 * 3 * 4` is arithmetic.

Rationale: iTerm2 parses the whole session name as HTML (`HTMLTabTitles`, CLI-18), which is what renders TITLE-05's `<b>` project accent, while what lands on line 2 is prose a person wrote: a task they typed, or the mode note TITLE-05a puts there. Both are written in the markdown everything else a Claude Code user types is written in, so the markers reached the tab as literal characters bracketing the word they meant to stress. Like the `<b>` accent it joins, this renders as intended only with HTML tab titles on; without them the tags and the escapes both show literally.

The translation belongs to the render, not to the state. `task` and `note` are stored, reported by `wip` and `show`, and diffed against the resolved snapshot as the text their author typed, so the markup exists only in the user var. Line 1 is untouched: a project is a directory name rather than prose, and `beacon_project` is also read by the badge (BADGE-01), which is not an HTML surface.

#### `TITLE-06`

Line 1 of the session name shall always lead with the `beacon_title_prefix` user var, which carries the declared **mode's glyph** (`pause` → `⏸`, `release` → `🚀`, `retro` → `📋`, `done` → `🏁`; `MODE_SPECS`) and, when no mode is declared, a **space**, or an **hourglass** (`⏳`) while the activity is `background` (HOOK-02a). While a block of known kind is pending (HOOK-03g) the lead is that kind's glyph instead, ahead of any mode's: `❓` for a question, `🔒` for a permission, `👀` for a review a caller holds (CMD-33). Each mode glyph is the one its status panel ribbon leads with (STATUS-09), so the tab and the band say the same thing.

The lead is never empty, so every label in the strip starts at the same inset and the column does not jitter between flush and indented rows. The dev value is whitespace rather than a mark for two reasons: a glyph asserting "development" would make the default read as a fifth phase, where it is the absence of a declaration (STATE-01 stores nothing for it, for the same reason); and a mark on the great majority of tabs carries no information while costing the rare marks the salience that is their whole purpose. The hourglass and the block glyphs are the exceptions because they carry information the color can't. Under the hourglass the session is calm, so its tab is the `idle` gray, yet it isn't ready for the user. Under a block glyph the tab is already red, and the mark says whether the session wants an answer or a grant, which decides whether the user can reply from memory or has to read what the tool is about to do. A block of unknown kind (an unanswered idle prompt) keeps the lead it had. A block glyph displaces a declared mode's because the slot holds one mark, and the block is brief and wants the user now; the mode's glyph returns when it clears. Otherwise a declared mode keeps its glyph, since the mode is the declaration.

This is the mode's **only cross-tab surface**, which is what makes it required rather than decorative: the status panel's ribbon (STATUS-09) is visible solely in the focused pane, and the tab color now reports activity (TAB-01). Until 2.5.0 only `paused` marked the title, so four of five modes were legible from another tab by color alone, and that color was about to be needed for something else.

The mode's *note* is not on line 1, and for a stood-down mode it is on line 2 (TITLE-05a); otherwise its home is the status panel's ribbon (STATUS-09), or line 1 of its status lines for a mode with no ribbon (STATUS-01), both of which have room for prose.

A glyph rather than the word, because line 1 is a single string shared by the tab and the single-line OS window title (§4.8): the two cannot differ (a separate window title would need the iTerm2 Python API over a websocket, which beacon does not use), so a compact mark serves both without a word crowding the tab. The trade is that the window title is not string-searchable by mode name. The glyph is set on entering a mode, through the `beacon_title_prefix` user var the name interpolates, and cleared on leaving it. While `tab.rich` is on, the lead rides the head of `beacon_label` (TITLE-08), and the dev lead is empty rather than a space (`RICH_DEV_TITLE_LEAD`): the rich lines under line 1 start flush, and so does a plain shell's label, so a space there would be the one inset in the column.

#### `TITLE-06a`

Each line of the tab label shall be indented by its own number of spaces: line 1 ahead of its mode lead (TITLE-06), line 2 ahead of the task. The tab style sets the default: `0` and `2` for `minimal` and `compact`, which is the label as it has always rendered, and `3` and `5` for `regular`. `tab.indent` in the user config (`{"line-1": <spaces>, "line-2": <spaces>}`, each 0 to 12, either optional) overrides it line by line, and a malformed value shall be recorded to the error log (`config.tab.indent`) and read as the style's default. A change of indent shall republish both lines, not only a change of their text.

Rationale: Regular on macOS 26 draws each tab as a pill whose corner radius is half the tab's height (`PSMTahoeTabStyle`), so a label at the usual inset starts inside the curve, and iTerm2 has no setting for the inset. How much clears it depends on the tab height and the font, so it is the user's to tune.

#### `TITLE-08`

While `tab.rich` is on (off by default, CMD-32), the tab label shall be drawn as iTerm2 **rich tab content** (iTerm2 3.7.10, NFR-13) rather than through the session name. The `beacon` dynamic profile (§6.6) declares two lines (`Tab Content Layout`, `Tab Content Lines`), in order, and `tab.rich` turns on its `Show Rich Tab Content`:

| Line | Slot | Text | Style |
|:---|:---|:---|:---|
| 1 | `beacon.label` | `\(user.beacon_label? == null ? terminalWindowName? : user.beacon_label?)` | regular size, bold, primary color; keeps its row when empty |
| 2 | `beacon.task` | `<font color="\(statusColor)">\(user.beacon_task_line?)</font>` | small, secondary color, lightweight HTML (TITLE-05b); collapses when empty |

While a Claude session is engaged, the plugin shall publish `beacon_label`, the line-1 lead (TITLE-06) followed by the resolved `project`, and `beacon_task_line`, the task (or the note, TITLE-05a) as line 2 renders it (TITLE-05b), together with the badge's `beacon_project` / `beacon_task`, in one `uservar-batch` (CLI-12). Each is republished when its value changes, gated on the resolved snapshot (RENDER-03), and every slot goes out on the first rich render after engagement or after `tab.rich` went on, whatever the snapshot holds. The snapshot keeps line 2's source text, so the diff turns on what resolved rather than on how it renders. The plugin shall set no session name and swap no profile (RENDER-07). On disengagement (HOOK-09) it shall **unset** `beacon_label` (CLI-03) and blank the rest, so line 1 falls back to the terminal-set title (`terminalWindowName`, the shell's OSC 0 title, TITLE-01) and the pane reads where it is again. Line 2 takes the color iTerm2 keeps with Claude Code's program status (RENDER-06c); beacon reads `statusColor` and never writes it. Every variable is read optionally (`?`), so a pane whose shell never sourced beacon, or a session with no status yet, draws an empty line rather than an evaluation error.

Rich content is a **window** setting: iTerm2 draws a window's lines from the profile the window was created with, whatever profile its sessions later run. So `beacon layout` makes `beacon` iTerm2's default profile while `tab.rich` is on (CLI-18d), the profile pins its parent to the user's previous default by Guid (§6.6), and a window opened before the default changed shows no beacon lines until it is replaced.

Rationale: rich lines remove every cost the session-name label carries: a second writer to defer to (TITLE-04), a name to hand back on disengagement, a tab height derived by hand for a second line iTerm2 did not center (CLI-18a), an indent per tab style (TITLE-06a), and an HTML-titles preference. The two writers own disjoint surfaces, and the precedence between them lives in the line's own expression rather than in either writer: the shell's last title is still set while Claude holds the pane, and a line that prefers the plugin's var while it exists needs no coordination. Unsetting rather than blanking is what returns line 1 to the shell: a blank label is still a label. The status colors the task line rather than taking a line of its own, as the modern look colored the subtitle (TAB-05). It is opt-in for now because the session-name label is the product of many iterations of tuning against real strips of tabs, and the rich label has yet to match it; the intent is to make it the default in the next minor release.

**TITLE-07 (retired).** A planning session blocked on its user led line 1 with a `?` ahead of the mode's glyph. It existed only to carry the attention signal the retired BADGE-09b displaced from the colour channel; with colour answering urgency again, it repeats what the always-painted channel already says. The glyph slot holds one value, and it is the declared mode's (TITLE-06).

### 4.9 Status panel (STATUS)

A session's free-text context (why it's parked, where its work lives) needs an always-visible, non-overlapping per-session surface. The iTerm2 badge cannot be one (it overlays scrolling terminal output; clearing the screen is only transient because the agent keeps printing). Claude Code's band above the prompt (`AbovePrompt`), drawn by a hooks module, can: it sits beside the session's own state, never overlaps output, carries links and buttons, and renders in any terminal.

Until 3.0 the same lines went to Claude Code's `statusLine` footer row, with an iTerm2 status bar beside it for the actions a row couldn't perform (§4.4). The band does both, so 3.0 makes it beacon's one surface inside Claude Code and retires the other two.

#### `STATUS-01`

beacon shall compose the session's **status lines**, which `beacon status-panel` answers as its `lines` alongside the head row (STATUS-06), **one line per class of information**, in this order, omitting any that is empty; when all are empty it shall print nothing rather than a blank row:

| Line | Carries |
|:---|:---|
| 1 | the declared mode's note, led by that mode's glyph (`MODE_SPECS`) and de-emphasized, for a mode with no ribbon (STATUS-09) |
| 2 | what the session has **delivered** (STATUS-03) |
| 3 | **open change requests**, each with its own title and the issues it closes |
| 4 | **open issues** no open CR on the row closes |

The panel draws each line on its own row, so a line per class beats packing one: it lets a glance separate what shipped from what is in flight from what it answers. Items *within* a line are joined by ` · `, one separator throughout, so the eye never has to learn two. Lines 3 and 4 each grow into a tree of further lines where their items depend on each other (STATUS-03 *Dependencies*).

`project`, `task`, and the mode's own name are not repeated here: the first two are the panel's head row and the tab's label, and the third is its glyph (TITLE-05, TITLE-06). These lines carry what the tab has no room for, the mode's free-text note among it, which is why the note lives in the panel and nowhere painted. A mode with a ribbon (STATUS-09) carries its note there, so line 1 omits it for that mode and holds only what else it carries; a mode with none (`retro`) keeps it here. The subcommand shall read only per-session state (no network, no `gh`/`glab`, no git) so it stays cheap enough for the panel's poll.

**Retiring the row.** `beacon install` shall remove a `statusLine` from the user's `~/.claude/settings.json` whose command runs `beacon statusline`, which a 2.x install wrote, since the row would repeat the panel's lines; it touches no other key and leaves a `statusLine` that runs anything else, which is the user's. `beacon doctor` warns while one remains.

#### `STATUS-01a`

The mode note shall render the same markdown emphasis as TITLE-05b, here as SGR bold and italic, each closed by its own attribute reset (`22` / `23`) rather than by `0`, which would also end the de-emphasized color the row opens around the whole segment, leaving everything after the first emphasized word at the terminal's default.

The ribbon (STATUS-09) draws the same emphasis from the same SGR.

Rationale: one note, written once, reaches two surfaces: the panel always (its ribbon, or this row for a mode with none), and line 2 of the tab while the mode is stood down (TITLE-05a). Rendering its emphasis on one and not the other makes the same text read differently depending on where it was read.

#### `STATUS-02`

The row shall carry the session's resolved URL (PROV-07) as a **clickable OSC-8 hyperlink** (`ESC]8;;<url>BEL <label> ESC]8;;BEL`, labeled with the resolver's label), so the deliverable is one click away; the status panel draws each OSC-8 span as a link (STATUS-06), and what a click opens is the terminal's decision, not beacon's. When no URL resolves, the segment is empty. The bare URL shall not appear as text; the label is the click target.

**Pre-session deliveries.** PROV-07's tack tier falls through to the most-recently-completed deliverable when the route has nothing open (`_tack_url_for` step b), so a fresh session on an idle route opened with a ref that shipped days earlier, the row crediting the session with work it never touched, through the one path HOOK-08a's wipe and STATUS-03's session scope leave open. The persisted link shall therefore substitute PROV-07's **location tiers** (an open PR/MR for the branch, else the branch tree, else the project) whenever the resolution names a route deliverable whose tack finished before `session_started_at`. Where the probe finds an open CR the row gains this session's own ref; otherwise it names a place, which is what the fallback is for. The substitution is scoped to this state: PROV-07's own chain is unchanged, and `copy-url` (CMD-14) still copies its answer.

The status lines shall **not** call `resolve_url`: the panel reads them on every poll, and that chain shells to git and can shell to `gh`/`glab`. The resolution is persisted as `resolved.url` / `resolved.url_label` by the hooks that already pay for it (HOOK-08, HOOK-08b), and the status line reads that state.

An **announced** change request is the exception to waiting for those hooks: the announcement carries the URL and the title outright, so the PostToolUse handler that records it shall publish the link then, rather than leaving the row naming the branch tree for the rest of a turn in which a change request was opened. This is the value the next per-turn publish would write (PROV-07 resolves tier 0 to the same CR), one hook earlier, so the two cannot disagree. It is resolved against the session's anchor rather than the announcing tool's cwd, so a change request announced in an unrelated checkout does not take over this session's link; a checkout below an anchor that is in no project is not unrelated (PROV-07).

The link and the panel's web button answer different questions: the link names this session's work, and the button opens the project's front page (STATUS-08).

#### `STATUS-03`

A session often crosses several deliverables as it moves (land `!3`, open `#4`, cross into another project's `#75`), and a single resolved URL shows only the one matching the current branch. The plugin shall therefore **accumulate** the deliverables the session has touched as `{ref, url, project}` entries in its `deliverables` state, from three sources:

1. **The bound tack route**: the deliverable URL and tracker links of each tack **this session touched**, in route order. PROV-07 answers a narrower question (*which one* URL does this branch point at) and returns a single URL per route, so it surfaces one ref out of everything a well-kept route records. Another project's deliverable the session merely crossed reaches the row only through this source.
2. **A sibling's announcement**: a `cr.merged`, `issue.created`, or `release.created` line in a tool's stdout, read by the same PostToolUse handler that supplies PROV-07's tier 0. Each names an artifact the session **produced**, which is what the other two sources cannot see: an issue filed from the default branch has no branch to be found by, a release exists only as a tag, and a merge is a state change no URL resolution reveals. Unlike the CR slot of tier 0 these accumulate: two announcements are two facts, not one superseding the other.
3. **Expansion**: what the forge links to an issue already on the row, and the stack under a CR the session touched (see *Expansion* below).
4. **PROV-07's resolution**, when it carries a `_deliverable_suffix` **and does not merely name a route deliverable that shipped before this session started**. Recorded last on each publish, so the deliverable in hand is the freshest entry and the furthest from the cap's eviction edge.

Sources 1, 3, and 4 are re-read on every publish, so their order within a publish is the order above. Source 2 is edge-triggered: it records when the announcement arrives and never again.

**Session scope.** A tack route's lifetime is the project's; the row's is one Claude session. A tack is in scope when it is **open** (`in_progress` or `pending`) or when it completed at or after the session's start, stamped as `session_started_at` at each fresh-start boundary alongside HOOK-08a's wipe. What the scope exists to exclude is the route's shipping history, which a long-lived route holds in full and which the row would otherwise present as this session's work; open work is the opposite case, and a `pending` tack's tracker link is exactly the "what is this for" the trailing line carries. Both open statuses count because a route is commonly kept with its tack marked done only at ship time; scoping to `in_progress` alone emptied the row for whole sessions, which is the state that made STATUS-03 read as broken. The stamp is beacon's own state rather than anything tack records, so the row's scope does not depend on tack's bookkeeping; with no stamp, only the open tacks qualify, so an unstamped pane gets a thin row rather than a stale one.

Both halves of the scope are required, and source 2 is the subtler one. `_tack_url_for`'s chain falls through to the most-recently-completed deliverable when no tack is active, so on a route with nothing open PROV-07 keeps naming work that shipped in an earlier session. That still names where the project's work lives, so PROV-07 itself is unchanged, but it is not an accomplishment, and recording it here credited the session with a delivery it had no part in. Without either half, HOOK-08a's wipe achieves nothing: acquisition re-offers the route on the next hook and refills the row with the project's shipping log. Keeping it out of the list is only half the reach: the fallback link renders the resolution directly whenever the list is empty, which is exactly the case a fresh session presents; see STATUS-02's *Pre-session deliveries*.

Branch and repo URLs are not deliverables and shall record nothing. Each entry's `project` is the bare forge identity (`gh:acme/widgets`) **derived from that entry's own URL**; the identity is resolved for this purpose alone, since nothing paints it. Taking it from the session's cwd was sound only while every entry came from the branch resolver, where the URL belonged to the current project by construction; an entry learned from a route can point anywhere, and cwd's identity would qualify another project's `#9` with this one's name.

A session with no tack route bound gets source 1 empty, and its row is what the announcements and the branch resolver find between them. Source 1 stays the broadest of the three because a route is a record of the whole unit of work; what beacon does not do is keep a **scanner over prose** beside it, hunting forge URLs in arbitrary tool output the way tack's `capture-urls.sh` does. An announcement is the opposite of that scan: a fact its publisher declared, matched by a key, on a line that means one thing.

The list shall be **deduplicated by URL**, and a re-touch shall move the entry to the end rather than duplicate it. It shall be **capped** (`DELIVERABLES_MAX`) with the oldest dropped, so the footer cannot grow without bound.

**Kind.** Each entry's kind is derived from its URL, never stored, so the distinction costs no state field and applies to entries recorded before it existed:

| Kind | URL | Renders |
|:---|:---|:---|
| `cr` | `/pull/<n>`, `/-/merge_requests/<n>` | `#`/`!`, full weight, leads the open lines, carries a title |
| `issue` | `/issues/<n>`, `/-/work_items/<n>` | `#`, dimmed, trails the CRs, untitled unless this session filed it (*Titles*) |
| `epic` | `/-/epics/<n>` | `&`, with the issues |
| `milestone` | `/-/milestones/<n>` | `%`, with the issues |
| `release` | `/releases/tag/<v>`, `/-/tags/<v>` | always delivered |

Sigils follow GitLab's own reference syntax, so a ref reads on the row the way it is typed into a forge comment. `/-/work_items/<n>` is GitLab's rename of `/-/issues/<n>`: both are live, and the API hands back the new form: a session that files an issue through `glab` gets that URL and nothing else.

An epic and a milestone are what work is *for* rather than what ships it, so they share the issue line rather than claiming one each and pushing the row toward the wrap the cap exists to prevent.

On GitHub a CR and an issue are both `#<n>`, so the line they sit on and the weight they carry are the only cues; GitLab's `!` already differs by sigil. Once the row names two projects (counting the issues an open CR closes), every ref is **led by its project** (`widgets#4`, `otherproj!9`), the last segment of the entry's forge identity, in GitLab's short reference form. Two projects on the row that share that last segment are each led by as many trailing segments of their path as tell them apart (`dotnet/ci!5`, `enterpriseservices/ci!3`): their links already differ, but the label is all a glance reads. The session's own project is no exception, since a bare `!16` reads the same in each. The session's own project counts as one of them, since the head row names it: a row whose refs all sit in the session's project has nothing for the qualifier to tell apart, so they read bare (`#4`), while a row whose refs all sit in one other project is qualified (`anchor#201`), because bare it reads as the head row's. The session's identity is persisted as `resolved.project_id` by the hooks that resolve the link, so the panel reads it rather than asking git. An epic or group milestone resolves to its group (`gl:acme`), so the group names it (`acme&7`). A release ref is a version rather than a sigil, so a space separates it (`widgets v2.0.0`). The one place a ref drops its project is directly under its stacked base (*Dependencies*), where the line above has just named it.

**Delivered.** An entry is delivered when a sibling announced its URL as merged, when its URL belongs to a tack that has gone `done` or `dropped`, when its forge record says it merged or closed during the session, or when its kind is `release`: a release tag URL only exists once published, so the kind settles it on its own. Delivered entries move to their own line and render `~<ref>~ <verb> <glyph>` in the release green (THEME-02): `merged 🏁`, `released 🚀`, `closed ✓`, and `closed ✗` for a CR closed without merging, which left the open lines but shipped nothing. The verb is muted against its ref, and the strike is decoration: a four-character struck ref is too subtle to be the signal on its own, and strikethrough is among the first attributes a terminal drops.

Shipping is rare and is what the session has to show for itself, so delivered work is **kept on screen** rather than cleared. The announced URLs persist in `announced.delivered`, apart from the entries they flag, because acquisition re-stamps every entry's flag on each publish and would otherwise clear a merge the moment the session touched anything else.

The three landed sources answer at different costs. The announcement is a fact its publisher read back from the forge before saying so, and it reaches a hook that was already running, so it neither drifts nor spends anything. The tack tier covers a merge by a publisher that announces nothing, and drifts if a tack is not kept current. The forge record (below) is authoritative and covers what neither sees, such as a merge made in the forge's own UI or from another session, at the cost of trailing the merge by up to `LINKS_TTL_SECONDS`; the record is read at render time rather than stamped onto the entry, because the refresher that learns the state writes the record and nothing else. An item the forge says left `open` **before** the session started is left off the row entirely: it is neither open work nor this session's delivery, which is the scope *Session scope* draws for the tack tier. With no session stamp it is left off too. A `closed` record keeps being read, since a close can be undone where a merge cannot, so a reopened item returns to the open lines.

**Forge record.** What the row shows about an open CR or issue beyond its ref (its title, its state (`open`, `merged`, or `closed`, with when it left `open`), whether an open CR has conflicts, the CRs or issues it waits on, the open CR it is stacked on, the issues it closes, and what it links to) is read from the item's forge through `gh` or `glab` and kept per URL in `deliverables.links`, apart from the entries, because the entry for the branch's own CR is rebuilt on every publish and would drop a field stored on it. The read is several network calls per item, which no hook can wait on (NFR-01), so the hooks that publish the row start `beacon refresh-links` **detached** whenever an open item, or one its record says closed, has no record or one older than `LINKS_TTL_SECONDS` (ten minutes), and the status line picks the result up on its next render; the interval is what lets a dependency added after a CR opened reach the row. A per-session lock keeps two refreshers from running at once; the refresher touches it before each item, so it ages out only when a refresher died. The refresher also reads what the row would expand to, a stack one base per pass, so an expanded CR joins the row already titled, and it writes `deliverables.links` and nothing else: the entries are the hooks' to change, so a refresher overlapping a hook (or outliving a HOOK-08a wipe) cannot clobber them. The record is replaced, never rewritten in place, so a concurrent reader never sees it empty. When a read changes an item's state, `waits_on`, or `stacked_on` from what its record held, every item joined to it through those edges (by the old record or the new) is marked for a fresh read in the same run, so a tree is redrawn from records read together: a merged base retargets what was stacked on it, and the row would otherwise draw the old shape for up to `LINKS_TTL_SECONDS`. Each URL is read at most once per run, which bounds the cascade. A read that fails is logged (`links`, read back by `doctor`) and recorded with its error, so an item whose links could not be read never renders as one that has none. The dependency reads are the exception to all-or-nothing, because a forge without the feature refuses them (GitLab Free has no MR dependencies; an older GitHub Enterprise has no issue dependencies): when only those fail, the record keeps the title, the closed issues and the expansion, leaves its dependencies unset rather than empty, and still carries and logs the error. An announced CR (`cr.created` / `cr.updated`) writes its `title` into the record at once and marks it for a fresh read, since an update can change what the CR closes or waits on. The status line itself still makes no network call (STATUS-01).

| Forge | CR | Issue |
|:---|:---|:---|
| GitHub | GraphQL `title`, `state`, `mergedAt`, `closedAt`, `mergeable`, `closingIssuesReferences`, and the open PRs whose head is its `baseRef` (none when the base is the default branch); REST `issues/<n>/dependencies/blocked_by` | GraphQL `title`, `state`, `closedAt`, `body`, `closedByPullRequestsReferences`; a second query for `blockedBy`, `blocking` |
| GitLab | `merge_requests/<n>` title, state, `merged_at`, `closed_at`, `has_conflicts`, `detailed_merge_status`; `/closes_issues`, `/blocks`; open `merge_requests?source_branch=<its target_branch>` from its own project (none when the target is the default branch, read from `projects/<id>` only when a candidate is left) | `issues/<n>` title, state, `closed_at`, description; `/links`, `/closed_by` |

**Titles.** An open CR shall carry **its own title**: the announced one until the forge read lands, the forge's after. The session's `task` stays the headline for the tab and is not borrowed here: one session spans several CRs, and titling each from the session's headline gave every entry on the row the same text. Titles are ellipsized past `STATUSLINE_TITLE_MAX` (72). A titled item's link shall run from its ref through its title, the `⚠` between them included, so the whole of it is the click target rather than the two or three cells of the ref; each keeps its own weight and color. The issues it closes stay links of their own. Issues stay bare: several share a line, and titling each would push the row toward the width fitting below. The exception is an issue this session **filed** (announced as `issue.created`): filing it is the session's own act rather than context it picked up, so it takes a line of its own, ahead of the shared issue line, and carries its title, the announced one until the forge read lands. The filed URLs persist in `announced.filed`, apart from the entries, for the reason `announced.delivered` does. A delivered CR drops its title, since that line is a ledger and the verb is its point.

**Closed issues.** An open CR that closes issues shall name them after its title as `(closes <ref>, <ref>)`, each a link, qualified like any other ref. An issue an open CR on the row closes shall not also appear on the issue line, so each issue reads once and the line that remains is the work no CR covers yet. GitLab serves an issue at both `/-/issues/<n>` and `/-/work_items/<n>`, so the match compares the two spellings as one.

**Conflicts.** An open CR whose forge record says it conflicts with its target shall carry `⚠` in red between its ref and its title. A conflict is what stops a CR that is otherwise ready, and it is invisible from the session: nothing local changes when the target moves underneath the branch. The mark sits before the title so *Width* never trims it. Both forges compute mergeability after a push and answer that they don't know yet (GitHub's `mergeable` reads `UNKNOWN`; GitLab's `detailed_merge_status` reads `unchecked`, `checking`, `preparing`, or `approvals_syncing`, during which `has_conflicts` reads false). An unknown answer clears the record's value rather than keeping the last one, since that described a head the branch has moved past, and a CR with no known answer carries no mark. The mark is as current as the record, so it can trail a conflict, or its resolution, by up to `LINKS_TTL_SECONDS`.

**Dependencies.** Where open items of one kind wait on each other (a CR on a CR, an issue on an issue), or a CR is **stacked** on another (its base branch is that CR's head branch), they shall render as a tree on lines of their own, one item per line, after the line of items that take part in no dependency:

```
site!16 login flow
agent!47 agent docs
theme!3 shared chrome
toolbox!159 doc generator
  ↳ site!5 settings page
    ↳ skills!14 input fixes
site!20 base refactor
  └┬ !21 api layer
   │ └ !23 ui polish
   └ site!22 cli flags
site!30 color tokens
  ├ !31 theme provider
  ├ !32 dark mode toggle
  └ !33 docs
```

Top to bottom is merge order by default, so what can move now leads; `stack_order` turns the tree upside down (see *Order* below). **What waits on open work is gray** (the item's own weight, gray in place of white), so the white refs are exactly the ones that can merge now; weight still separates a CR from an issue, so the blocked state takes a hue rather than a weight. The two relations answer different questions, so each takes its own glyph family, gray like what it leads: a dependency is declared on the forge and says *merge that first*, while a stack is a fact of the branches and says *this is built on that*, so it merges as the base does and is retargeted when the base merges. A stacked CR hangs off its base in box-drawing, as a branch would, and its stack joins the row with it (*Expansion*). A **run** of a stack, each CR stacked on the one before and waiting on nothing else on the row, and the only item on the row hanging off that one, which is in turn the only one hanging off its own base, keeps one column rather than stepping in a level per CR, as a forge's stack page lists it: `├` on each CR and `└` closing the run, so a nine-CR stack fits instead of walking off the right edge. A lone stacked CR is a run of one, led by `└`. Since `├` then says *the next line is built on this one*, a **fork** (two or more stacks off one base) can't use it to say *another stack off my base follows*, or a fork of two would draw exactly as a run of three: a fork opens with `└┬` under its base, and its stacks hang off the `┬`'s stroke one cell in, the first beside the `┬`, then `├` while another follows and `└` on the last, the stroke `│` holding that column on the lines between. A run ends at a CR with more than one stack on it, which forks under it; a CR with siblings off its own base starts no run, since the fork's stroke holds that column, so what is built on it steps in under its ref. Drawn directly under its base it drops its project, since a stack is one repo's branches and the line above just named it; placed under anything else, it keeps it. A dependency is led by the arrow `↳`, an ordering rather than a joint (`↳` rather than `⤷`, since common terminal faces carry it). A CR that is both stacked and waiting is led as a stack, the structural relation. Stack and dependency edges share one layout, so the rules below apply to both.

An item that waits on nothing sits at the margin; an item that waits on others hangs under the deepest of them, one step in from its ref, which is one step per level of its longest chain of waits, but for a run of a stack, which keeps its first CR's column, and a fork's stacks, which sit one cell further in, under the `┬`. It is placed directly after the last of the items it waits on, so the several items one CR waits on collect as the block above it, and a branch of the tree reads under its own parent. Only edges between items on the row count: the row can order only what it shows, and a merged prerequisite has stopped mattering. A stack meets this by bringing its bases onto the row; a dependency brings nothing, since what a CR waits on can sit in any project and any state, where a stack is one repo's open branches. A cycle, which a forge should not allow, has its edges dropped rather than its items. Within a block, newest first still applies. Where two items share some but not all of what they wait on, the block above one of them can hold an item it does not wait on; the tree still reads top to bottom as a valid merge order, which is the question it answers.

**Order.** Which way a tree reads is the user's, by `stack_order` in the user config (CMD-32): `merge`, the default, draws it as above, what can merge now on top; `top` follows every **stack** edge the other way, so each stack hangs from its top (the CR being worked on) at the margin, in white, and its bases follow under it, gray, down to the bottom of the stack, as a forge's stack page lists it: a line under a stack joint is then what the line above it is built on, and the layout and glyphs above apply unchanged, a straight stack being a run, `├` on each base and `└` on the bottom one. A **dependency** keeps its way round in both orders, so `↳` always says *merge that first*, and a prerequisite in another repo that a stack's bottom waits on is drawn above the stack, its other dependents under it as in merge order, rather than hung below the stack, where it could show only one of them. Whichever order, an entry's joint is chosen by its relation to the line it hangs off (`↳` for a dependency, box-drawing for a stack), a tree draws its prerequisites before its stacks, so a stacked CR that also waits on something reaches its line under its own base and its run stays whole, and where an entry hangs under more than one (a base two stacks are built on, drawn top first), it hangs off the line directly above it when that is one of them, so its joint always meets a line it touches. White there marks what the session is editing rather than what can merge now; that is the order's point. Only the trees change: the line of items in no dependency still leads. A `stack_order` that is neither shall be recorded to the error log (`config.stack_order`) and read as `merge`. Rationale: the two orders answer different questions. Merge order keeps what the session waits on in front, which favors keeping a stack short; top first keeps the CR being edited in front, which a long-lived stack (a release branch under test, say) wants. Neither is wrong, so the panel offers a toggle (STATUS-06) rather than the spec picking one.

**Expansion.** When an issue is on the row, the open items its forge record links to shall join the row (a merged CR or closed issue stays off the open-work lines): the CRs that close it, the issues it blocks or is blocked by, GitLab's `relates_to` links, and whatever the `Refs` / `Closes`-style lines its description **opens** with name (`Refs #3, !4, group/proj#5`, or a URL). Only the opening lines count: a reference further down is prose, and following every passing mention would fill the row with noise. Expansion is **one hop**: an item on the row only by expansion (`deliverables.expanded`) is not expanded in turn. That keeps the row to work adjacent to what the session touched and bounds the forge reads a publish can cause.

A **stack** is the exception. When an open CR the session touched directly is stacked (*Dependencies*), the open CRs under it join the row, followed down `stacked_on` to the CR that targets the default branch. Without them the row shows the top of a stack with no `└` under anything, since the base the edge points at is not on the row; the stack is what says *this merges after that*, and the session's CR is not ready until what is under it merges. The walk follows `stacked_on` alone, so it is bounded by the stack rather than by what the forge links, and it starts only from a directly touched CR: an issue's expanded CR does not bring its stack, which would be the second hop the rule above excludes. A merged or closed base, or a dropped one, ends the walk down that side. The CRs **above** the session's CR do not join: they merge after it, so they change nothing it waits on, and finding them is a forge read per level that `stacked_on` does not already answer. GitHub's linked-stack object (`PullRequest.stack`) is not read: it answers only on GitHub, only for a stack someone linked, and only on a host whose schema has it, where `stacked_on` already answers on both forges for any stack.

An expanded item never reorders or replaces one the session touched directly: it ranks older than every direct entry, so the `DELIVERABLES_MAX` cap evicts expanded items first, and none is added while direct entries fill the row. Among expanded items, a stack's bases rank newest, nearest base newest, so a stack deeper than the room direct entries leave keeps the bases nearest the session's CR: those carry the edges that place it, and the part of the stack that shows stays joined. The walk stops at that room, so a base the cap would cut costs no forge read. The refresher learns a stack a base per pass, so a deeper base is recorded after a nearer one; each publish puts the expanded items back in rank order, and writes nothing when they already are. Touching an expanded item directly makes it direct. A dropped item (CMD-24) stays off. Both comparisons treat GitLab's `/-/issues/<n>` and `/-/work_items/<n>` as one item.

**Width.** Claude Code sets `COLUMNS` to the terminal width before it runs the status-line command, whose output it captures. A line wider than that shall be shortened from its titles inward, so the refs survive: every title is capped shorter, which trims the longest first, down to `STATUSLINE_TITLE_MIN`; then the titles are dropped, keeping refs, `(closes …)`, indentation, and `└`; only then is the line left for the terminal to cut. Lines split only where items depend on each other, so the CR and issue lines still collect entries until they fill. With no `COLUMNS` (a manual run) no line is fitted.

A row with no entry to show (none touched, or every one left off by *Delivered*'s session scope) falls back to the single resolved URL of STATUS-02: the same rendering with one element, and held to the same session scope by that clause's *Pre-session deliveries*.

The status panel is the home rather than an iTerm2 surface: the refs are only useful if you can click through to them, and the band carries them as links in any terminal.

#### `STATUS-04`

While a review is held (CMD-33), the status panel (STATUS-06) shall draw it on the slab (STATUS-09), as `beacon status-panel` names it in `review`: `👀 in review` in bold in the gutter under the project, the glyph the tab carries, then the target in the hint color beside it, a URL target linked to itself and neither form shortened, on a hue of its own (`REVIEW_PANEL`). Its status lines shall be empty in place of STATUS-01's, so the target isn't drawn twice; when the review is released the usual lines return, derived from state as always, with nothing stored and restored to make that happen. Its label sits above a declared mode's, as `👀` leads ahead of the mode's glyph on the tab (TITLE-06), and the slab takes its hue. A held review never folds a tab stack tile (WIP-19), since it wants the user.

Rationale: the tab says a window wants the user; it can't say what the review is of, and a session that has moved between checkouts or written several commits leaves the user unsure which changeset, drafted note, or CR the open viewer holds. A path is too long for either tab line, and the status line is the per-session surface with room for one. It displaces the usual lines rather than joining them because the review is what the user has to act on before anything those lines list.

**STATUS-05 (retired in 3.0).** `beacon status-panel` beat a heartbeat while the panel drew, and `beacon statusline` (2.x; its lines are now `status-panel`'s `lines`) printed nothing while it was fresh, so the `statusLine` row stepped aside rather than repeat the panel's lines. With the row retired (STATUS-01) there is nothing to step aside, and `beacon status-panel` only answers the head row (STATUS-06).

#### `STATUS-06`

beacon shall ship a Claude Code hooks module, the **status panel** (`hooks/status-panel.tsx`), that draws in the band above the prompt (`AbovePrompt`) in every session, with nothing to turn on:

- **The head row**, as `beacon status-panel` names it from the session's state and local git at `anchor.cwd` (no forge): the mode glyph, for a mode with no ribbon (STATUS-09), whose ribbon otherwise leads with it; the project, in bold; the branch, led by its ahead/behind glyphs and colored by its sync state (THEME-03), linked to its tree when it has an upstream (an untracked branch has no page to open), and never wrapped: the task truncates first; and the task, which on the slab (STATUS-09) takes the ribbon's text color rather than the hint, since it is the session's headline and the default branch should recede behind it.
- **Two buttons** docked at the panel's top right, at the end of the head row, which always opens the panel; reading near to far: the editor on the session's directory, labeled as the command it runs (`code .`, the editor's program then `.`), then the project page (`web →`, left off with no remote), each label replaced by the button's configured `label` (STATUS-08), in THEME-03's action hues. Each is drawn as a chip, its label padded by a cell each side on a ground a step above what it sits on (the slab's hue lifted 18% toward white, enough that the chip reads as a control at rest, STATUS-09, else a fixed gray), as a plain button, so the terminal adds no brackets and the pointer inverts the chip as one block. Pressed, they run `beacon open-code` / `open-url` on `anchor.cwd` (STATUS-08), and a failure answers as a toast. Both are drawn only once `anchor.cwd` is recorded.
- **The order toggle**, while the status lines draw a stack (STATUS-03): an arrow in the first cell of the gap left of the top line of the first tree holding one (`stack_order_line`, an index into `lines`; null with no stack, since a tree of dependencies alone reads the same in either order), `↓` in merge order, the stack growing down from its base, and `↑` drawn top first, hanging from its top (`stack_order`), in the tree's own gray. It names the order in force rather than the one a press would choose, so it reads as how the tree is drawn, as the dashboard's sort switch does (WIP-10), and it sits beside what it changes rather than among the head row's actions. Pressed, it runs `beacon config stack-order toggle` (CMD-32) and reads the panel again at once.
- **The status lines** under it, as `beacon status-panel` answers them in `lines` (STATUS-01), each starting four cells in from the panel's edge: two of indent, then two that hold the order toggle on a tree's top line and are blank on every other, so every line starts in one column. They hang from the edge rather than from the project's column, so a long project (a deep cwd) leaves the titles their width rather than truncating them. On the slab the review's and mode's labels sit in a gutter under the project, above the status lines (STATUS-04, STATUS-09). They keep the SGR roles they print with (a CR bold, a delivery struck through; `STATUSLINE_*_SGR`) rather than restating them.

It shall draw nothing of any other session, and read none: no `wip`. A session that has written no state yet, as at its start before the first hook lands, shall draw nothing rather than a placeholder. It shall read its rows at the session's start, at each turn's start and end, every 15 seconds, and when the band is uncollapsed, the 15-second read continuing while the band is collapsed, since the footer's mode label (STATUS-09) still shows then. Each read shall name the Claude session asking (`beacon status-panel --session <id>`), and the directory that session started in (`--root`, which a shell `cd` doesn't move). Where the state records a different session the answer shall carry the project, the branch, and the buttons alone, with no task, mode, review, links (STATUS-11), or status lines, and those only when the recorded anchor is that directory; otherwise it shall carry none of them, since a `claude` started elsewhere in the same pane is no continuation of the ended one and its project would name the wrong place. Such an answer shall be marked `settling`, and the panel shall read again a second later, up to ten times, rather than at the next 15-second read: the new session's first hook lands in moments. On a `/clear` the panel shall read again. Rationale: `/clear` ends the conversation but not the pane, Claude Code starts no session for the module there, and the fresh start's hook wipes the pane's state (HOOK-08a) only after the module hears the end; a read in between would carry the ended conversation's task, mode, review, and deliverables into the one that replaced it. What the answer keeps is what the wipe leaves, so the panel has nothing to catch up on once it lands.

Rationale: in a fullscreen session the band is the one place beacon's lines can sit beside the prompt with links the user can click and buttons they can press, in any terminal, which is why it replaced both the `statusLine` row and the iTerm2 status bar. It answers for this session only: the band's rows come out of the conversation's height, and the sessions view (`wip`, `watch`, `serve`) is where the other sessions belong. The head row resolves only this session's record and skips its route, so the panel never pays for `wip`'s scan of every session. It carries no activity color: the band only ever shows the session in front of the user, whose spinner and prompts already say what it is doing, and a fill that is idle gray most of the time reads as noise. The project page is a button rather than a link on the project's name because it runs the user's own `web` command when one is set (STATUS-08), which a link can't. The panel needs a Claude Code that loads hooks modules (2.1.287 and later).

**STATUS-07 (retired in 3.0.1).** The status panel registered a `/beacon` command whose one action, `switch`, opened the session switcher's pane (FOCUS-08, retired with it). The panel registers no command.

#### `STATUS-08`

The status panel's two buttons shall run their commands through `beacon open-code [<dir>]` and `beacon open-url [<dir>]`, each reading its **`cmd`** from a `buttons.<name>` block in the user config (`~/.config/beacon/config.json`), where `<name>` is `code` or `web`, and the status panel and the tab stack (WIP-22) drawing its optional **`label`** in place of the default text (STATUS-06):

```json
{ "buttons": { "web": { "cmd": "git web" }, "code": { "cmd": "code -n", "label": "↗ editor" } } }
```

A field the `buttons` block leaves blank or absent shall be read from 2.x's `statusbar.buttons.<name>` block, field by field. Rationale: 3.0 moved the block from `statusbar.buttons` when the panel replaced the iTerm2 status bar, and a 2.x user's editor command reverted to `code` with nothing to say why. The config's format and schema are to be replaced (#97); until then, the old path keeps working.

A blank or absent `cmd` means the default, so there is no third "explicitly disabled" state to interpret: `code` for the editor, and for `web` the empty string, which opens the **project page**, the web URL of the directory's `origin` remote, normalized the way PROV-07's project tier normalizes it (an SSH remote, `git@` or `ssh://`, becomes `https://<host>/<path>`). It is not PROV-07's full chain, whose answer is already the status lines' link (STATUS-02). Outside a repository, the default shall open the **group page**: the forge group (or GitHub owner) the clones below the directory belong to, read from their `origin` URLs rather than guessed from the directory's name, which need not match. A child directory that is a clone counts for its own group; any other child counts through the first clone inside it, up to two levels further down, so a directory of subgroups maps the same way, and a directory at or above a forge's top level (a directory of groups, or of forges) counts for the forge's own front page. When the clones disagree, the group whose last segment matches the directory's name wins, and otherwise the group more than half of them name, so a few stray clones filed beside a group's checkouts don't hide it. With neither, the command shall exit with a status of its own (3), the candidate pages on stdout one a line, most common first, and the reason on stderr, rather than guess; given `--choose <url>` naming one of those candidates, it opens that one, and refuses any other URL. On that exit the status panel shall ask which page to open (Claude Code's question dialog, the first four offered, any typed in under Other), then run the command again with `--choose`. A directory with neither an `origin` remote nor clones below it shall exit non-zero with a message naming the directory. The status panel shows the web button for a session anchored in such a directory, from the group, or the candidates, found at SessionStart (HOOK-08), since its head row is polled and a directory of clones is read one clone per child. Rationale: clones live in directories that mirror their forge groups, the same convention `git web` follows, and from one of those directories the button otherwise had nothing to open. The config is read at **press time**, so a new command applies with no reinstall.

An unqualified program shall resolve by `PATH` first and, failing that, by asking the user's **login shell** (`$SHELL -lc 'command -v <app>'`); an absolute path is used as given. A hooks module's process, like an iTerm2 action shell before it, has no interactive `PATH`, so a `shutil.which` lookup alone misses `/opt/homebrew/bin` and `/usr/local/bin`, where an editor CLI installs. When the program can't be resolved by either route, the command shall exit non-zero with a message naming the command and the config key to set, and shall **not** fall back to another launch mechanism: a silent `open -a` would ignore the configured editor without the user knowing.

Each `cmd` receives the directory by the route that suits what it opens:

| Button | How the directory is handed over |
|:---|:---|
| `code` | **appended as the final argument** (`code -n <dir>`): an editor's job is to open that path |
| `web` | the command's **working directory**, with no argument added: `git web` and its kin read the repo they are standing in |

A `cmd` may also **position** values itself, through placeholders expanded at press time:

| Placeholder | Value | When it can't resolve |
|:---|:---|:---|
| `{dir}` | the directory | never; it is always known |
| `{project}` | the resolved project name for that directory | empty outside a recognized project |
| `{branch}` | the current branch | empty outside a git repo |

1. **`{dir}` suppresses the `code` append.** A command that places the directory itself shall not also receive it appended. Only `{dir}` does this.
2. **Expansion is per-argument, after the shell split.** A value containing spaces stays one argv entry, and a value can never introduce an argument.
3. **An argument that expands to nothing is dropped**, rather than passed as an empty string a program would read as a positional argument the user never wrote.
4. **An unrecognized `{name}` is an error** naming the known placeholders. `{{` and `}}` are literal braces, and a bare `{}` is not a placeholder, so `find -exec … {} \;` survives verbatim.

The values cost a git probe each, so they shall be resolved only when the `cmd` contains a placeholder. Beyond substitution a `cmd` carries no shell semantics: it is split (`shlex`) and executed directly, never through a shell. A command needing a pipeline belongs in a script on `$PATH`.

Color is deliberately **not** configurable here: the button hues carry THEME-03's roles, and a per-button knob cannot hold that invariant on its own.

#### `STATUS-09`

While the session declares a mode, the status panel shall show it in two places, both from `beacon status-panel`'s `mode` (STATUS-06), which names the mode's glyph, label, ribbon hue (`band`), note, and whether it is stood down (STATE-15), all from `MODE_SPECS` (STATE-13):

- **The ribbon.** For a mode with a `band` hue (`pause`, `release`, `done`), the whole panel shall be drawn as one slab of that hue: a row of its background above and below (never half-block glyphs, which a terminal draws a few pixels narrower than a background cell, leaving the ground showing at the corners), a cell of it either side, and every row between on it. The head row leads; under it, the mode's glyph and label in bold sit in the gutter the project's column makes (STATUS-06), beside its note in the hint color, with STATUS-01a's emphasis. The gutter widens to the label where the project is shorter, so the branch and the note start together. A mode with no note holds its row alone, above the status lines, which hang from the panel's edge (STATUS-06). No row of the panel shows the terminal's ground between rows of the hue. Its colors are THEME-02a's. The head row and line 1 drop the glyph and the note the ribbon carries (STATUS-06, STATUS-01). `retro` has no hue and no ribbon: its glyph stays on the head row and its note on line 1.
- **The footer label.** The mode's label (`paused`, `releasing`, `retro`, `done`) shall be added to the dim mode labels Claude Code draws at the right of the prompt footer (`SessionMode`), after Claude Code's own (`memory paused`), and not added twice. The dev cycle adds nothing.

Rationale: through 2.x a mode's cue inside the pane was its background, painted by swapping the pane into the mode's iTerm2 profile (RENDER-05, retired). Only iTerm2 could draw that, and 3.0 decouples beacon from iTerm2 wherever a surface allows. The band is Claude Code's own and renders in any terminal it runs in, and it reaches as far as the background did: the focused pane, which is what a pane cue is for, since the tab glyph (TITLE-06) is what carries a mode across tabs. A three-row bar in the mode's hue is the background in miniature, and it can say what the background could not: the note. The footer label is there for the band collapsed, which hides the ribbon but not the footer: Claude Code already says `memory paused` there, so a parked session reads in the same words. The hues are dark grounds under light text rather than signals, so a mode still claims no activity hue (THEME-02).

#### `STATUS-10`

While the declared mode is `done`, and in no other mode, the status panel shall draw a **`/clear`** button on the mode label's own row (STATUS-09): two cells after the mode's note, or after the label when there is no note. It takes no row of its own, and the note shall truncate before the button does. It is the same chip as the head row's buttons (STATUS-06), with its text in the ribbon's text color (THEME-02a). Pressed, it shall run Claude Code's own `/clear` in that session with no confirmation, and a refusal shall answer as a toast. It needs no directory, so it shall be drawn whether or not `anchor.cwd` is recorded. Its label is fixed and it reads no `buttons` block (STATUS-08): it runs one built-in command, so there is nothing to configure. The dashboard's tiles (WIP-22) shall not draw it.

Rationale: `/clear` is the usual step between one piece of work and the next in the same pane, and it was the one next move the panel didn't offer. It discards the conversation, so a button always on show would put that one stray click away in the middle of a task; `done` is the session saying it is finished, which is also why no confirmation is asked. It follows the note because it is the next step after what the note says (`safe to exit`), and it stays away from `code` and `web` because those two open the session's directory and page in any mode, where this ends the session; sharing the label's row keeps the panel the height it was. In 3.2 it was docked at the panel's bottom right, which with no status lines put it directly under `web`: two chips of one width and one ground, read as a single two-line button. Its position moves with the note's length, which is the cost. Its label is the command it runs, slash included, as `code .` is: `clear` alone didn't say what it clears. The fresh start wipes the mode (HOOK-08a), so the button goes with the session it ended. Its text takes no hue because each one already names an action, a branch state, or a delivery (THEME-02, THEME-03). It stays off the tiles because clearing a session belongs in that session's own pane, and a serve route that could do it would be a new kind of write.

#### `STATUS-11`

The status panel shall draw the session's own links (CMD-34), which `beacon status-panel` answers as `links` (`{label, url, emoji}` each, in the order they were set), at the end of the head row ahead of the buttons (STATUS-06). Each shall be a link rather than a chip, its emoji then its label, in the project page's action hue (THEME-03), and shall not shrink: the task truncates first. They need no directory, so they shall be drawn whether or not `anchor.cwd` is recorded. The dashboard's tiles (WIP-22) shall draw them in the same place.

Rationale: every other link on the panel is one beacon worked out, so a page only the user knows about (the day's work tracker, a runbook, a design doc) had no place but the `web` button's `cmd`, which every session shares and which costs the project page. A link rather than a button because there is no command to run: the terminal can show where it goes, copy it, and open it. The head row rather than the status lines because those carry deliverables, whose order, weight, and color all mean something (STATUS-03) that a bare page doesn't have.

## 5. Non-functional Requirements (NFR)

### 5.1 Performance

#### `NFR-01`

Hook handlers shall complete within 250 ms in the common case so as not to perceptibly delay Claude Code interactions.

#### `NFR-03`

The shell integration shall add no perceptible latency to prompt redraw: the per-prompt path shall spawn no process, `git` included, past the one memoized read of a project root's origin URL.

#### `NFR-04`

A single CLI invocation shall complete within 50 ms in the common case. The `focus` subcommand may exceed this since it shells out to `osascript` to drive Apple Events; it shall complete within 500 ms.

### 5.2 Robustness

#### `NFR-05`

A provider that throws an exception shall not block other providers in the chain.

#### `NFR-06`

When an optional integration is unavailable (`tack`, `gh`, or `glab` absent, or `osascript` unavailable off-macOS), the plugin shall degrade gracefully: text signals continue to work, the affected provider or action is skipped, and no hook or command fails. Every remaining integration is a `$PATH` binary probed with `_which`.

#### `NFR-07`

The plugin shall function in directories that are not inside any recognized project (no git, no manifest).

#### `NFR-12`

A swallowed failure shall not be a silent one. Every site that suppresses an error to satisfy NFR-06 shall record it per DIAG-01, so the guarantee that a display failure cannot crash a hook does not also make it undetectable.

### 5.3 Isolation

#### `NFR-08`

Per-session plugin state shall be keyed by a stable session identifier so concurrent sessions do not interfere.

### 5.4 Compatibility

#### `NFR-09`

The first implementation shall target iTerm2 on macOS with zsh.

#### `NFR-10`

The architecture shall not preclude additional render-target CLIs (`beacon-tmux`, `beacon-kitty`, etc.), additional shell adapters (`shell/beacon.bash`, `shell/beacon.fish`), or additional driver plugins (consumers other than Claude Code).

#### `NFR-11`

The CLI shall be usable independently of the plugin (e.g., from a shell script, a CI job, or another tool), so future drivers can adopt it without taking a Claude Code dependency.

#### `NFR-13`

While `tab.rich` is on (TITLE-08), the iTerm2 render adapter shall require **iTerm2 3.7.10 or later**, read from the installed app bundle's `CFBundleShortVersionString`. Where the installed iTerm2 is older, `install` shall warn, name the version required and `config tab.rich off` as the way back, and carry on (CMD-08); `config tab.rich on` shall warn the same way (CMD-32); and `doctor` shall report it as *bad* (DIAG-05). A version that can't be read shall not be refused. With `tab.rich` off, the session-name label needs no particular release, and none of these checks run.

Rationale: on an older iTerm2 the `beacon` profile's rich-content keys are unknown and ignored, and with rich tabs on the profile carries no session-name label either, so a pane would show no label while every render reported success. The user opted in, so beacon says so rather than choosing the other label for them; iTerm2 updates itself in place, so the remedy is an update or the switch.

---

## 6. Architecture

### 6.1 Layers

```
┌──────────────────────────────────────────────────────────┐
│  Inputs (Claude session)        Inputs (plain shell)     │
│  ├─ Hook events                 ├─ `beacon` commands     │
│  ├─ Slash commands              ├─ precmd                │
│  └─ Ambient-rule signals        └─ preexec               │
└──────────────────────────────────────────────────────────┘
            │                           │
            ▼                           ▼
┌──────────────────────────────────────────────────────────┐
│  Per-session state (§6.2), keyed by pane or by terminal  │
│  ├─ override.{...}   ├─ mode {name,note}   ├─ activity   │
└──────────────────────────────────────────────────────────┘
            │                           │
            ▼                           ▼
┌────────────────────────┐  ┌────────────────────────────┐
│  COR Resolver          │  │  shell/beacon.zsh, per     │
│  → (value, provenance) │  │  prompt: reads its own     │
└────────────────────────┘  │  session, no subprocess    │
            │               └────────────────────────────┘
            ▼                           │
┌────────────────────────┐              │
│  beacon-iterm CLI      │              │
│  (the only writer to   │              │
│  iTerm2's own controls)│              │
│  ├─ uservar ├─ set-name│              │
│  ├─ tab-color, badge-* │              │
│  ├─ set-profile, clear │              │
│  └─ focus              │              │
└────────────────────────┘              │
            │                           │
            ▼                           ▼
     /dev/tty (iTerm2)        /dev/tty (any terminal):
                              OSC 0 title + prompt segment
```

### 6.2 State storage (plugin only)

```
state/<session-hash>.override.{project,task}  # OVR-01: only where a provider chain sits below
state/<session-hash>.anchor.slug            # PROV-01 / HOOK-08: tack's unique repo label for the anchored project root
state/<session-hash>.anchor.icon            # PROV-08: discovered project icon path
state/<session-hash>.mode                   # RES-06/-07: {"name","note","by","parked"} — declared; absent = dev; by = "sweep" and parked = {since} for a park (STATE-16)
state/<session-hash>.activity               # RES-06: idle|working|blocked|error|background — hooks only, no override tier
state/<session-hash>.permission_mode        # PERM-01: the mode Claude Code reported — `plan` is the one beacon reads
state/<session-hash>.pending-attention
state/<session-hash>.review             # CMD-33 / HOOK-17: {target,skill,at} of the review a caller holds the session blocked on
state/<session-hash>.latest_turn        # WIP-11: most recent turn {role,text,at} for the sessions view
state/<session-hash>.iterm_session_id   # FOCUS-02: iTerm2 session GUID (focus handle)
state/<session-hash>.iterm_profile      # TITLE-04: the profile the pane opened with, disengagement's handback
state/<session-hash>.tty                # HOOK-15: the pane's terminal device, for the idle sweep's render (WIP-21)
state/<session-hash>.resolved           # last-rendered snapshot {project,task,mode,activity,planning,color_state,title_prefix,profile}
state/<session-hash>.resolved.url       # STATUS-02: PROV-07's URL (its location tiers when the answer shipped pre-session), persisted so the row never re-resolves
state/<session-hash>.resolved.url_label # STATUS-02: its display label (the link text)
state/<session-hash>.resolved.project_id # STATUS-03: the anchored project's forge identity (`gh:acme/widgets`), or `local:<dir>` for a checkout with no forge remote, which a ref outside it is qualified against
state/<session-hash>.deliverables       # STATUS-03: [{ref,url,project}] this session has touched
state/<session-hash>.deliverables.dropped  # CMD-24: URLs the user took off the row, so acquisition doesn't re-add them
state/<session-hash>.deliverables.links    # STATUS-03: per-URL forge record {title,state,landed_at,closes,waits_on,stacked_on,expand,fetched_at,error}
state/<session-hash>.deliverables.expanded # STATUS-03: URLs on the row only by expansion, which are not expanded in turn
state/<session-hash>.links              # CMD-34: [{label,url,emoji}] the session was given for its status panel
state/<session-hash>.announced.cr       # PROV-07 tier 0: {uri,title,root} of the CR a sibling announced this session
state/<session-hash>.announced.delivered # STATUS-03: URLs a sibling announced as merged this session
state/<session-hash>.announced.filed     # STATUS-03: issue URLs a sibling announced as filed this session
state/<session-hash>.announced.route    # WIP-02: {session,route,tacks[],ended} of the binding tack announced
state/<session-hash>.session_started_at # STATUS-03: the window acquisition is scoped to (HOOK-08a)
state/<session-hash>.guest_of           # HOOK-12: the pane this session was refused, and what re-keys its later hooks
```

Session hash is SHA-1 (truncated to 12–16 chars; collisions are not a security concern) of the session seed. On iTerm2 the seed is the pane **GUID** (the segment of `$ITERM_SESSION_ID` after the last colon), which is stable for the pane's life; the full `$ITERM_SESSION_ID` is *not*: iTerm2 rewrites its `wNtNpN` positional prefix when a pane is moved between windows, tabs, or splits, so seeding on the full id fragmented a pane's state into a fresh bucket on each move. Off iTerm2 the seed is `claude-session:$CLAUDE_CODE_SESSION_ID` (kept whole), then the tty name, then `default`. A `claude` started from inside a live session inherits that pane's id, so a SessionStart that finds the pane held by another session takes the `claude-session:` seed instead (HOOK-12).

State, cache, and the error log live in **one directory every caller computes the same way**: `$BEACON_DATA_DIR` when set (the test suite and the demos point it at a scratch directory), else `beacon` under the XDG state home (`$XDG_STATE_HOME/beacon`, default `~/.local/state/beacon`). Hooks, slash commands, the on-PATH wrapper, and the status panel all derive it from the environment, so there is no record of it to agree on. The serve service is the exception, since a launchd or systemd unit starts without the login shell's environment: `serve install` writes the dir it resolved into the unit as `BEACON_DATA_DIR`, and changing either variable afterwards takes another `serve install`.

It is deliberately **not** `${CLAUDE_PLUGIN_DATA}`, though Claude Code hands every hook one. That directory is per install: `beacon-<marketplace>` for a marketplace copy, `beacon-inline` for a plugin loaded from a local directory. Through 2.x beacon kept its state there, so a machine running both (the installed build in most sessions, a working tree in others) split its sessions between two trees, and the sessions view, which can read only one, silently left out every session the other install ran. 2.x recorded the last hook's directory at `$XDG_CONFIG_HOME/beacon/data-dir` for the contexts that get no `CLAUDE_PLUGIN_DATA`; that record flipped between the two trees with whichever install ran a hook last.

**Adopting 2.x state.** The first invocation of a 3.0 build shall copy the state, cache, and log every 2.x install left in Claude Code's per-install dirs (`<plugins>/data/beacon-<marketplace>` and `beacon-inline`; a `beacon-*-inline` belongs to another plugin) into the data dir, the newer copy winning where two dirs hold the same file and each copy keeping its mtime, which the activity window reads (WIP-03). It records that it did, so later invocations pay one stat, and removes the 2.x `data-dir` record. It leaves the old dirs in place: they are Claude Code's, and a session started before the upgrade keeps its 2.x hooks, which write there until it restarts. `serve` re-runs the adoption each minute for that reason, copying only the state and cache an old dir wrote since the pass before, so a file 3.0 deleted stays deleted; the log is adopted on the first pass only. `doctor` names an old dir still being written.



Every directory the plugin creates under the data dir shall be mode `0700`, and every file it writes there mode `0600`: the state files, the per-pane cache, the error log, and an `export` dump alike. The mode is set explicitly rather than inherited from the process umask, and re-applied on each write, so a tree created before this converges instead of keeping the umask's permissions for the life of the install. Rationale: `latest_turn` / `latest_turn_full` are transcript-derived (the user's own prompts and the agent's replies, verbatim), and the umask that happens to be in effect is the wrong thing to decide who can read them. A `0755` home directory, the default on most Linux distributions, leaves the whole tree readable by every other account on the machine.

The guarantee is a POSIX one. Windows has no umask, and its `chmod` sets only the read-only flag, so the mode the plugin passes has no effect there and access is governed by the ACLs the containing profile carries; the plugin still passes it rather than branching on platform. What the plugin does owe Windows is that the descriptor it writes through is opened in binary mode, so the CRT's text mode cannot translate newlines beneath the text layer that already translates them, which would corrupt a compressed `export` and double every line ending.

The shell side and the CLI are both stateless: each shell prompt recomputes project + branch and republishes via the CLI; each CLI invocation emits its escape sequence and exits.

This directory is the unit of backup and restore: `export` / `import` (DUMP) serialize every `<hash>.<field>` file here verbatim and reconstruct them elsewhere, preserving each session's newest mtime so the restored sessions keep their activity-window ordering (WIP-03). `cache/` is not backed up; it is regenerable per-pane state.

### 6.3 CLI: `beacon-iterm`

A single Python 3 script with subcommand dispatch. Dependencies:

- **stdlib only** for every subcommand: `uservar`, `badge-format`, `badge-color`, `tab-color`, `set-profile`, `clear`, `focus`, and `set-name`. beacon has no third-party Python dependency.
- `focus` shells out to `/usr/bin/osascript` (Apple Events); on a non-macOS host where `osascript` is absent it exits non-zero.

The escape-sequence subcommands open `/dev/tty` lazily, write, flush, and close; `focus` invokes `osascript` and exits. No persistent process, no shared state.

### 6.4 Plugin: `beacon`

Python 3 script reacting to hooks and slash commands. Owns the COR resolver, all state files, and the orchestration policy that decides which CLI calls to make for each resolved-state change.

The plugin invokes the CLI via subprocess. It does **not** implement any iTerm2 escape sequence directly; that is exclusively the CLI's job.

The plugin's `SessionStart` handler (HOOK-08) anchors the session and persists its resolved URL, and records the iTerm2 session GUID as the session's focus handle (FOCUS-02). The `Stop` handler (HOOK-08b) re-resolves the chip subset each turn from the anchor cwd so branch / URL changes the agent or user made during the turn become visible: the user's interactive shell `precmd` cannot fire while Claude is running. This duplicates project / branch / URL resolution from `shell/beacon.zsh`; the two sites are kept in sync; the contracts are the `(display, state, indicator)` triplet driving the branch slots and the project-name resolver mirrored from `_beacon_project_name`.

### 6.5 Shell integration: `shell/beacon.zsh`

Sourceable file the user adds to `.zshrc`. It makes a plain shell a beacon session of its own, so `beacon pause`, `beacon set task`, and the other declarations work the same in a shell as in a Claude session; only the driver differs (the user's commands rather than hooks). The shell's session is keyed on its terminal device (`$TTY`), the one identity every terminal gives a pane: the plugin seeds a process with no Claude session on `os.ttyname` (§6.2), and the snippet hashes the same device once at source, so the state `beacon` writes is the state the prompt reads. A command typed in a plain shell only writes that state, and the shell paints it: the plugin renders a pane only for a Claude session, and every requirement that says it re-renders after a command means that pane. Sourcing the snippet starts the session fresh, removing whatever the bucket holds, as HOOK-08a does for a Claude session: a terminal device is handed to the next terminal once its last shell exits, so the bucket can hold what an earlier shell declared. A nested `zsh` on the same terminal starts it fresh too.

`precmd` reads the session's `mode` (a JSON object the plugin writes with non-ASCII unescaped, read by two regex matches) and its `project` / `task` overrides with zsh's own `$(<file)`, which forks nothing, and draws two surfaces with sequences every terminal takes:

| Surface | Sequence | Carries |
|:---|:---|:---|
| Window title (TITLE-01) | OSC 0, sent at every prompt and before every command, from hooks kept last in their arrays: the title is shared with anything else that writes it (a prompt framework naming the running command, a program such as Claude Code, its exit), so a gate on its having changed would leave another writer's title up | the mode's glyph, the project (an override, else the project the cwd is in, else the abbreviated cwd), and the task override |
| Mode segment, while a mode is declared | the end of `PS1`, in parentheses, filled with the mode's band in 24-bit color or unfilled for a mode with none: `<prompt> (⏸ paused · idle)` | the mode's glyph and label (STATUS-09's, from `MODE_SPECS` through CMD-27), and its note |

The segment is part of the prompt rather than printed before it, so anything that redraws the prompt (a clear, Ctrl+L, a resize) redraws it too. The shell remembers what it appended and swaps it out each prompt, so a theme that rebuilds `PS1` gets it back on the end rather than stacked. The note is the user's text inside a prompt string, so the shell escapes `%`, and under `promptsubst` also `$`, backquote, and backslash: a note shall print as typed and never run.

`preexec` leaves a `pause` when the next command line runs (STATE-04), removing the mode file with the `zsh/files` builtin, which is all `write_mode` does to leave a mode.

Both write to `/dev/tty`, not stdout, so nothing the snippet emits can land in a caller's captured output. The snippet refuses to load when `/dev/tty` cannot be opened for writing, since a shell with no controlling terminal has no surface to paint. The prompt path runs no subprocess: the project root's origin URL is memoized for the life of the shell, and the state is read by the shell itself. Source time costs one `shasum` for the session key, and python only when the `shell-init` cache (CMD-27) is stale.

The snippet names no terminal. Through 3.1 it carried the iTerm2 adapter's half of a plain pane (a switch into the `beacon` profile, the badge format, a `beacon_title` user var, and a backgrounded `set-name` gated on the pane's engagement marker), so a shell outside iTerm2 drew nothing at all. In iTerm2 a plain shell's title now reaches the tab the way any program's does, through the user's own profile; a Claude session in the same pane is still painted by the plugin (§4), which hands the pane back to that profile when it ends (TITLE-04).

### 6.6 Badge format, color, and the base profile

**Text** is delivered per-session via OSC `SetBadgeFormat`:

```text
\(user.beacon_project)\(user.beacon_task)
```

The task slot is empty when no task is resolved (RES-04), so the rendered badge is just the project. When a task is set, the slot becomes `: <task>` and the badge reads e.g. `beacon: render-on-badge`.

Two writers set this format:

- **Shell integration** sets it once on source (interactive zsh sessions).
- **Plugin** sets it on the first render of each session (covers non-zsh, ssh, and edge cases where the shell snippet didn't run before Claude Code started).

Once set, iTerm2 re-evaluates the format whenever a referenced `user.*` variable changes, so subsequent project updates flow in automatically.

**Sizing** is delivered via the **base `beacon` dynamic profile**. The profile carries badge sizing (BADGE-13), font, and margins, and no Keyboard Map, so the parent profile's key bindings apply in a beacon pane (FOCUS-07, retired). It also carries the pane-scoped `AWDS Pane Option: Recycle`, so a split opened from a beacon pane starts where that pane is. It is not made iTerm2's default; sessions are switched into it at runtime via `set-profile` (CLI-14): the plugin at SessionStart for Claude panes, the shell integration on source for interactive panes.

The template also declares the rich tab lines (TITLE-08) with `Show Rich Tab Content` off. Writing the profile cascades `tab.rich` to that key and, while it is on, drops `Allow Title Setting` and `Title Components` so both inherit from the parent (TITLE-02, TITLE-03). While it is on, `beacon` is made iTerm2's default instead (CLI-18d), and nothing switches into it. As the default it would resolve a parent named `Default` to itself where no profile carries that name, so the write pins `Dynamic Profile Parent GUID` to the user's own default, read from `Default Bookmark Guid`, whenever `tab.rich` is on or `beacon` is already the default; once the preference names `beacon`, the parent the profile already carries stands. It is never left parentless.

`install` writes this one profile, `beacon`, and no other: the activity color states are OSC overlays with no profile of their own, and a mode paints nothing on the pane (RENDER-05, retired). Through 2.x it was named `beacon-dev`, beside a mode profile per mode that painted the pane (`beacon-pause`, `beacon-release`, `beacon-done`); 3.0 renamed it once it was the only one, keeping its `Guid`, which is what iTerm2 keys a dynamic profile on.

**Colors come from the parent profile.** The base profile names a `Dynamic Profile Parent Name` and carries no color of its own, which is what leaves a beacon pane in the user's own scheme (the table's "user's profile" rows below). iTerm2 stores each color twice, as a plain key (`Background Color`) and a light/dark pair (`Background Color (Light)` / `(Dark)`), and reads whichever set the profile's `Use Separate Colors for Light and Dark Mode` switch selects. beacon leaves that switch to the parent: a stock iTerm2 profile ships it **on** with a near-white plain key, so forcing it off paints a blinding light background over a dark-mode pane. The one color beacon does set in the profile, the `idle`-gray badge default (BADGE-09), is written to all three keys, so it lands whichever set the parent selects. The parent's values are copied in when iTerm2 loads the dynamic profile, not referenced live, so a later change to the parent's own colors reaches beacon's profile on the next render (CMD-23), not on the edit.

`install` also sweeps any beacon profile it did not just write, so a profile whose name retired (`beacon-dev`, and the 2.x mode profiles) stops appearing as an orphaned row in iTerm2's picker. The sweep is keyed on what was written rather than on a list of past names (which is what had every rename since 0.x accumulating in the source), and a candidate must *declare* itself a beacon profile (a `Name` in beacon's namespace), since `DynamicProfiles/` is a directory beacon shares.

**Color** is delivered by OSC on top of whichever profile is active: `tab-color` (CLI-11) and, when the badge is enabled, `badge-color` (CLI-10) set the color state's hex on every render (RENDER-04). A color change never swaps a profile, so there is nothing to wipe and no flicker, and neither does a mode change. Only engagement swaps (RENDER-07); because `SetProfile=` wipes session OSC (§6.10), that swap is followed by re-emitting the badge format, user vars, and color.

The color reports activity alone:

| `activity` | Color state (BADGE-09, BADGE-09a) |
|:---|:---|
| `idle`, `background` | `idle` |
| `working` | `working` |
| `blocked`, `error` | `blocked` |
| any, while a prompt is pending or a review is held | `blocked` |

Every mark that can lead the tab (TITLE-06), with what the status panel shows beside it (STATUS-09), in the order the slot resolves them:

| Lead | Glyph | Status panel |
|:---|:---|:---|
| block: `question` / `permission` / `review` (HOOK-03g, CMD-33) | `❓` / `🔒` / `👀` | unchanged |
| mode `pause` | `⏸` | muted-purple ribbon; `paused` in the footer |
| mode `pause`, set by the idle sweep (STATE-16) | `💤` | slate ribbon; `inactive` in the footer |
| mode `release` | `🚀` | launch-sky navy ribbon; `releasing` in the footer |
| mode `retro` | `📋` | no ribbon; `retro` in the footer |
| mode `done` | `🏁` | near-black ribbon; `done` in the footer |
| activity `background`, no mode (HOOK-02a) | `⏳` | unchanged |
| none of the above | a space | unchanged |

No lead swaps a profile: every engaged pane sits in `beacon` whatever leads its tab, and the user's own background shows through in every mode.

The color and the lead resolve independently: `release` while blocked on a permission is the `blocked` color under `🔒`, with the release ribbon still in the band, and the `🚀` returns when the block clears.

**Engagement gating (BADGE-14)** sits orthogonal to this: an unengaged pane publishes no `user.beacon_project` user var and sets no badge color, so it reads like an unmanaged terminal. The first beacon-aware action populates the user var (badge text appears), switches the pane into the `beacon` profile (RENDER-07), and sets the badge color. `beacon clear` reverses this, clearing the user var and reverting badge / tab color to `default`.

### 6.7 Render flow (plugin)

```
hook fires
  ↓
write activity + permission_mode  (or, for a declared mode, write mode{name,note})
  ↓
resolve()  → state{project, task, mode, note, activity, planning, pending_attention}
  ↓
apply(state):
  load prev resolved snapshot (or empty on first render)
  place engagement marker for this pane                        # BADGE-14
  # The surfaces resolve from their own axis, and nothing arbitrates.
  color_state = blocked if state.pending_attention             # BADGE-09a, sticky
                else ACTIVITY_TO_COLOR_STATE[state.activity]   # BADGE-09
  prefix      = MODE_SPECS.get(state.mode, {}).get("glyph", "")   # TITLE-06
                or DEV_TITLE_LEAD                              # a space, not a mark
  if prev.profile != beacon (covers first render, and a 2.x profile):
    beacon-iterm set-profile beacon                            # RENDER-07
    beacon-iterm badge-format <template>                       # re-emit: SetProfile wipes OSC (§6.10)
    re-publish beacon_project / beacon_task user vars          # re-emit (non-empty only)
    force tab-color (+ badge-color) for color_state            # re-emit
  if color_state changed (and no swap above):
    beacon-iterm tab-color <hex>                               # OSC, RENDER-04
    beacon-iterm badge-color <hex>                             # OSC, only when the badge is on
  if prefix changed (or swap): publish beacon_title_prefix      # TITLE-06 / -07
  badge text = project (never decorated); task suppressed when mode == done  # BADGE-11 / STATE-12
  # a mode's note is not painted here — it surfaces in the status panel (STATUS-09 / STATUS-01)
write state/<sid>.resolved (snapshot incl. color_state, title_prefix, profile)
```

Diff-against-previous keeps the per-render escape-sequence count low: a typical mid-session render emits one OSC call (the tab color), and only when the color state actually changed. Engagement is the heavier path (swap + re-emit), and it fires once per pane. A mode transition costs the glyph's user var; its ribbon and footer label are the status panel's to draw on its next read (STATUS-09).

### 6.8 Ambient rules

`rules/keep-session-labeled.md`, emitted into context at SessionStart by `hooks/emit-rules.sh` (HOOK-10), is where the model's side of beacon lives: keep the `task` headline current, defer to a bound tack route and to the user's `/rename`, leave `activity` to the hooks, and don't narrate the invocation. The plugin ships no skill; SKILL-01..03 (retired) say why the rule is the better home.

### 6.9 Slash commands

Two, both thin shims onto CLI subcommands, and each is a command only for a reason the CLI can't cover. `/beacon:pause [<note>]` (CMD-25) is the one mode a user parks by hand. `/beacon:install-beacon [--dir <path>]` (CMD-26) has to run from `${CLAUDE_PLUGIN_ROOT}`. Everything else (every other subcommand, and every mode a skill enters) goes through the `beacon` CLI on `$PATH` (CMD-13), which costs no model turn. Both commands are user-invocable only, so nothing the model reaches for is a slash command.

### 6.10 Known iTerm2 caveats

1. **Escape sequences require `/dev/tty`** when invoked from non-TTY contexts.
2. **Status bar action chips don't honor `remove empty components`** (retired in 3.0 with the status bar, §4.4).
3. **Status bar coprocess actions don't interpolate `\(user.*)`** (retired in 3.0 with the status bar, §4.4). The status bar's buttons read the pane's cwd from a per-pane handoff file for this reason, and a second handoff file for the URL drifted from the chip beside it (#5); the status panel reads beacon's state directly, so neither has a place to drift. What outlives it is the key: beacon keys per-pane files and handles on the GUID segment of `ITERM_SESSION_ID`, not the full id, since iTerm2 rewrites the `wNtNpN` positional prefix when a pane moves but the GUID is stable for the pane's life (FOCUS-02).
4. **SwiftyString comparison expressions are unreliable across iTerm2 versions** (retired in 3.0 with the status bar's branch slots, §4.4).
5. **Dynamic profile filename.** `install` writes the `beacon` profile (`beacon.json`) into `~/Library/Application Support/iTerm2/DynamicProfiles/`. The filenames are unconstrained by iTerm2; the directory is the contract, and the profile *name* (not filename) is the OSC contract for `SetProfile=` (CLI-14). iTerm2 reloads the directory live, so the write needs no restart.
6. **Profile switch wipes session OSC overrides.** `OSC 1337 SetProfile=` clears session-specific OSC overrides for the keys it sets, including `SetBadgeFormat`. The badge format therefore lives in the profile JSON's `Badge Text` key as a backstop so it survives a switch. The plugin switches profiles once, into `beacon` at engagement (RENDER-07); through 2.x it also switched between the base and a mode profile on a mode transition (RENDER-05, retired). After the swap the plugin re-emits the OSC the switch wipes (badge format, `beacon_project` / `beacon_task` user vars, and badge / tab color), so the badge keeps its text and color. This wipe is one of the reasons the color is re-emitted on every render rather than on a transition (RENDER-04): a `SetProfile=` beacon did not issue (a nested `claude` disengaging in the pane, HOOK-12) wipes the same overrides without moving anything a snapshot gate could compare.
7. **The session name *is* the session's profile `Name`.** iTerm2's AppleScript `set name of session` (the only Apple Events path to the name, and what `beacon-iterm set-name` drives, CLI-15) writes a session-scoped override of that session's copy of the profile `Name` key. There is no separate session-name field. Reading a beacon-engaged pane back shows `profile name` as the raw `TITLE_FORMAT` template while `name` shows it interpolated. The dynamic profile on disk is untouched and `set-profile` still matches `beacon`, so nothing functional breaks, but any iTerm2 diagnostic that quotes the profile name quotes beacon's template instead. The one seen in practice is the short-lived-session warning, *"A session ended very soon after starting. Check that the command in profile `<template>` is correct"*, which is unactionable by construction: the `beacon` profile sets no `Command` key at all (they inherit `Dynamic Profile Parent Name`), so beacon has no command that could be wrong. Dismiss it, or suppress it per profile via the warning's own button; it says nothing about the pane that died. Avoiding the override would mean giving up Apple Events for the iTerm2 Python API over a websocket, which beacon does not use (TITLE-06).

   The override is also why disengagement hands the pane back **before** blanking the badge user vars (TITLE-04, HOOK-09): the vars are everything `TITLE_FORMAT` interpolates, so a pane stranded on the managed template with them blank renders a blank tab label and a blank OS window title, and nothing else would ever reclaim it.

---

## 7. Implementation

### 7.1 Repo layout

```
beacon/
├── README.md
├── AGENTS.md
├── CLAUDE.md
├── SPEC.md                         # D1 — behavioral specification
├── docs/                           # docsify sources; the build adds index.html and spec.md
│   ├── README.md                   # docsify landing page
│   ├── _sidebar.md
│   └── favicon.svg
├── bin/
│   └── beacon-iterm                # D2 — CLI executable
├── .claude-plugin/                 # D3 begins
│   └── plugin.json
├── hooks/
│   ├── hooks.json
│   └── status-panel.tsx            # the status panel, a Claude Code hooks module (STATUS-06)
├── rules/
│   └── keep-session-labeled.md     # ambient rule, emitted at SessionStart
├── commands/
│   ├── install-beacon.md
│   └── pause.md
├── dashboard/
│   └── index.html                  # WIP-10 reference dashboard
├── iterm/
│   └── profile.json.template       # the `beacon` dynamic profile (§6.6)
├── scripts/
│   └── beacon                      # plugin entry: resolver + handlers
└── shell/
    └── beacon.zsh                  # zsh hooks (precmd/preexec): a plain shell's title and mode segment
```

Through 2.x `iterm/` also held the watermark pipeline (`marks.py`, `watermark.py`, `make-bg.py`, and the `resources/` they generated) behind the mode profiles' backgrounds; it went with them in 3.0 (RENDER-05, THEME-02b, both retired).

### 7.2 Install model

Plugin install (via Claude marketplace) places the tree at `~/.claude/plugins/cache/<author>/beacon/<version>/`. The user then runs `beacon install` once per machine. That command:

1. Adds a `source "<plugin-root>/shell/beacon.zsh"` line to `.zshrc`, marked with a sentinel comment so future upgrades update the path in place.
2. Writes a `beacon` wrapper to `~/.local/bin/beacon` (or to `--dir`) that execs the source script at the install-time path (CMD-13).
3. Writes `~/.zsh/completions/_beacon` and inserts `fpath=(~/.zsh/completions $fpath)` before the user's existing `compinit` (or appends `fpath` + `compinit` if neither is present).
4. Writes the `beacon` dynamic profile into iTerm2's `DynamicProfiles` directory (§6.6), and sweeps the beacon profiles it did not write, the 2.x `beacon-dev` and mode profiles among them.

The user's default profile is never changed: sessions switch into the `beacon` profile at runtime via `set-profile` (§6.6, RENDER-07), and no hook or render writes an iTerm2 preference. The one path that writes a preference is `configure --write` (CLI-18), which the user runs or `install` runs when a setting differs (CMD-08). It asks whether to restart iTerm2 now or apply at the next quit (CLI-22), and orchestrates the quit-write-relaunch itself.

Nothing written by these steps auto-refreshes on plugin upgrade: the wrapper at `~/.local/bin/beacon`, and the `.zshrc` `source` line each bake a path to the root they were installed from. The plugin's `SessionStart` hook (`hooks/cli-freshness.sh`) reports any that no longer reach the loaded root and nudges the user to run `/beacon:install-beacon` (CMD-26), the plugin-root door, not the stale wrapper's own `install` (HOOK-14).

## 8. Out of scope

- **Painting the tab title.** The **window** title *is* now painted (§4.8, TITLE): it carries the mode glyph and `project`, and survives `/rename`. The **tab** *title* (iTerm2's own, distinct from the session name beacon sets) is not: the session name already supplies the two-line label and the glyph (TITLE-05, TITLE-06), so there is nothing left for a second title to say.

  How the window title was solved (the earlier blocker, for context): the title bar is OSC-dominated: Claude Code sets its title via OSC and re-emits it on every render, so beacon is structurally never the *last* OSC writer, and a profile `Custom Window Title` interpolated string is ignored outright (only the session *name* interpolates user variables). The fix is not to out-write the OSC but to remove it from the chain: the profile sets `Allow Title Setting: false` so iTerm2 ignores terminal-set titles, and beacon supplies the title via the session *name*, set out-of-band through Apple Events (`set-name`, CLI-15), which is immune to the contention. `titleOverride` via the iTerm2 Python API would also work but needs a websocket transport beacon does not have; the session-name path reuses the `osascript` transport `focus` already uses.
- Render targets other than iTerm2 (tmux, kitty, web, etc.): architecture allows future `beacon-tmux` etc., but 1.0 ships only `beacon-iterm`.
- Shell adapters other than zsh (bash, fish): same architectural posture.
- Drivers other than Claude Code (other agents, CI hooks): the CLI is usable from any caller, but only the Claude Code plugin ships in 1.0.
- Cross-machine session sync.
- Historical state browsing (timeline of status transitions, time-on-task).
- Mobile / remote notifications.
- **Session-to-session messaging and wake-ups.** Claude Code carries its own cross-session `SendMessage`, including an opt-in one-shot notice when a peer next goes idle. beacon publishes each session's state for the *human* to read (the sessions view, the dashboard, the pane) and never delivers, subscribes to, or waits on anything on a session's behalf. Published state is readable by whatever wants it; a message bus owes delivery to a named recipient, which is a different contract and a different failure mode.
- Integration with external task systems (Linear, Jira) as a `task` provider.
- Stage transitions driven by file-content analysis.
