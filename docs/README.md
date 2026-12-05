<div class="ph-hero" style="--accent: color-mix(in srgb, var(--color-purple) 54%, light-dark(black, white))">

<h1 class="ph-lede"><span class="ph-name">beacon</span> what every session is doing.</h1>

<div class="ph-badge"><img class="ph-mark" src="favicon.svg" alt="beacon" width="26" height="26">

[](_tags.md ':include')

</div>

</div>

It surfaces which project, what task, and what's happening right now, so you can scan every session without focusing each one. Most of it works in any terminal Claude Code runs in; iTerm2 adds the tab:

- a **sessions view** that reads across all your sessions and works in any terminal (`wip` / `watch` / `serve`): click a live session to focus its iTerm2 window
- a **[status panel](/statusline)** in Claude Code's band above the prompt, in any terminal: the session's project, branch, and task, the change requests and issues it's working, and buttons for the project page and your editor
- **per-pane painting in iTerm2**: a labeled tab, colored by what Claude is doing and marked by the phase you declared
- **[`beacon pick`](/cli?id=beacon-pick)**, a picker ⌘K opens at a zsh prompt in iTerm2: type to find a session, ↵ to raise it

> [!TIP]
> Coming from beacon 2.x? [What's new in 3.0](/whats-new) covers the panel, modes, and the one command to run after updating.

A glance across the windows tells you which session needs you:

<!--
  Bespoke sessions figure drawn in HTML from the spec palette (COLOR_PALETTE,
  THEME-02) rather than screenshotted, so it stays crisp and on-brand and needs
  no macOS/iTerm2. Same hues and idioms as the .pf- figures on /iterm/layout and the
  .pal- ones on /palette.
  Keep the hexes in sync with scripts/beacon. The play-by-play narrative it
  replaces still lives in plugin.yml's suite.session (read by the marketplace hub).
-->
<style>
@import url('https://fonts.googleapis.com/css2?family=JetBrains+Mono:wght@400;500;600;700&display=swap');
.sessions {
  --ground: #21222c; --panel: #282a36; --line: rgba(139,233,253,0.14);
  --fg: #f8f8f2; --muted: #b8bed6; --faint: #9599a8; --sep: #7e8290;
  --idle: #8b8fa0; --working: #ffb86c; --blocked: #ff5555; --cyan: #8be9fd; --green: #50fa7b;
  --mono: "JetBrains Mono", ui-monospace, "SF Mono", Menlo, monospace;
  margin: 1.4rem 0 1.75rem;
  padding: 1.35rem 1.3rem 1.4rem;
  border: 1px solid var(--line);
  border-radius: 16px;
  background:
    radial-gradient(130% 130% at 88% -20%, rgba(255,85,85,0.13), transparent 52%),
    radial-gradient(120% 130% at 4% 118%, rgba(139,233,253,0.06), transparent 48%),
    linear-gradient(180deg, #262735, var(--ground));
  box-shadow: inset 0 1px 0 rgba(255,255,255,0.035), 0 26px 64px -22px rgba(0,0,0,0.65);
}
.sessions-head { display: flex; align-items: baseline; gap: 0.65rem; flex-wrap: wrap; margin: 0 0.15rem 1.05rem; }
.sessions-head .k { font: 600 0.68rem/1 var(--mono); letter-spacing: 0.22em; text-transform: uppercase; color: var(--faint); }
.sessions-head .h { font: 400 0.9rem/1.4 var(--mono); color: var(--muted); }
.sessions-grid { display: grid; grid-template-columns: repeat(3, 1fr); gap: 0.8rem; }
@media (max-width: 620px) { .sessions-grid { grid-template-columns: 1fr; } }
.fl-card {
  position: relative;
  border: 1px solid var(--line);
  border-left: 4px solid var(--sep);
  border-radius: 12px;
  background: var(--panel);
  padding: 0.85rem 0.9rem 0.95rem;
  animation: fl-rise 0.6s cubic-bezier(0.22, 1, 0.36, 1) both;
}
.fl-card:nth-child(1) { animation-delay: 0.05s; }
.fl-card:nth-child(2) { animation-delay: 0.15s; }
.fl-card:nth-child(3) { animation-delay: 0.25s; }
@keyframes fl-rise { from { opacity: 0; transform: translateY(14px); } to { opacity: 1; transform: none; } }
.fl-top { display: flex; align-items: center; gap: 0.5rem; }
.fl-dot { width: 9px; height: 9px; border-radius: 50%; flex: 0 0 auto; box-shadow: 0 0 0 3px rgba(255,255,255,0.03); }
.fl-proj { font: 700 0.98rem/1.2 var(--mono); color: var(--fg); white-space: nowrap; }
.fl-win { margin-left: auto; font: 500 0.66rem/1 var(--mono); letter-spacing: 0.06em; color: var(--faint); text-transform: uppercase; }
.fl-task { margin-top: 0.5rem; font: 400 0.82rem/1.35 var(--mono); color: var(--muted); }
.fl-task b { font-weight: 400; color: var(--faint); }
.fl-foot { margin-top: 0.7rem; display: flex; align-items: center; gap: 0.5rem; }
.fl-branch { font: 400 0.72rem/1 var(--mono); color: var(--cyan); }
.fl-state { margin-left: auto; font: 600 0.68rem/1 var(--mono); letter-spacing: 0.05em; text-transform: uppercase; }
.fl-card.busy    { border-left-color: var(--working); }
.fl-card.busy .fl-dot   { background: var(--working); }
.fl-card.busy .fl-state { color: var(--working); }
.fl-card.ready   { opacity: 0.9; }
.fl-card.ready .fl-dot   { background: var(--idle); }
.fl-card.ready .fl-state { color: var(--idle); }
.fl-card.blocked {
  border-left-color: var(--blocked);
  background:
    linear-gradient(180deg, rgba(255,85,85,0.10), rgba(255,85,85,0.03)),
    var(--panel);
  box-shadow: 0 0 0 1px rgba(255,85,85,0.35), 0 14px 34px -12px rgba(255,85,85,0.4);
}
.fl-card.blocked .fl-dot   { background: var(--blocked); animation: fl-pulse 1.8s ease-in-out infinite; }
.fl-card.blocked .fl-state { color: var(--blocked); }
.fl-card.blocked .fl-branch { color: var(--working); }
@keyframes fl-pulse {
  0%, 100% { box-shadow: 0 0 0 0 rgba(255,85,85,0.55); }
  50%      { box-shadow: 0 0 0 6px rgba(255,85,85,0); }
}
.fl-here { margin-left: auto; padding: 0.12em 0.46em; border-radius: 5px; font: 700 0.6rem/1.4 var(--mono); letter-spacing: 0.07em; text-transform: uppercase; color: var(--ground); background: var(--working); white-space: nowrap; }
.fl-cap { margin: 1.05rem 0.2rem 0; font-size: 0.86rem; line-height: 1.55; color: var(--muted); }
.fl-cap b { color: var(--fg); font-weight: 600; }
.fl-cap .red { color: var(--blocked); font-weight: 600; }
@media (prefers-reduced-motion: reduce) {
  .fl-card { animation: none; }
  .fl-card.blocked .fl-dot { animation: none; }
}
</style>

<div class="sessions">
  <div class="sessions-head">
    <span class="k">Your sessions</span>
    <span class="h">three windows · one wants you</span>
  </div>
  <div class="sessions-grid">
    <div class="fl-card busy">
      <div class="fl-top"><span class="fl-dot"></span><span class="fl-proj">widgets-web</span><span class="fl-here">you're here</span></div>
      <div class="fl-task">refactor the cart drawer</div>
      <div class="fl-foot"><span class="fl-branch">feat/cart-drawer</span><span class="fl-state">working</span></div>
    </div>
    <div class="fl-card ready">
      <div class="fl-top"><span class="fl-dot"></span><span class="fl-proj">auth-svc</span><span class="fl-win">win 2</span></div>
      <div class="fl-task"><b>idle, waiting for a prompt</b></div>
      <div class="fl-foot"><span class="fl-branch">main</span><span class="fl-state">at rest</span></div>
    </div>
    <div class="fl-card blocked">
      <div class="fl-top"><span class="fl-dot"></span><span class="fl-proj">checkout-api</span><span class="fl-win">win 3</span></div>
      <div class="fl-task">rebase on main: <b>merge conflict in the refund handler</b></div>
      <div class="fl-foot"><span class="fl-branch">fix/refunds</span><span class="fl-state">needs you</span></div>
    </div>
  </div>
  <p class="fl-cap">You're heads-down in <b>widgets-web</b>. Meanwhile <b>checkout-api</b> went <span class="red">red</span> and has been waiting the whole time. The color pulls your eye before you think to check.</p>
</div>

> [!TIP]
> Want to see it first? [Try the demo](/demo): one command seeds fictional sessions and serves the real dashboard, no setup and no real sessions. Read the full behavioral spec on the [Specification](/spec) page.

Weighing this against tmux, Zellij, a worktree orchestrator, or a terminal built for agents? [Why beacon?](/why) lays out who else is in the space and what each one asks you to give up.

## Platform support

The sessions view reads session state and paints no pane, so it runs anywhere Python 3 does. The per-pane painting is an iTerm2 render adapter, so it's macOS + iTerm2 only. A coworker on Windows or a non-iTerm terminal gets the whole sessions view and skips only the decorations.

| Capability | Where it works |
|:---|:---|
| Sessions view (`wip`, `watch`, `serve`, and the browser dashboard) | Any OS, any terminal (needs Python 3) |
| Status panel above the prompt | Any OS, any terminal (needs Claude Code 2.1.287 or later) |
| Per-pane painting (tab label, color, and mode glyph) | macOS + iTerm2 |
| Pick a session from the keyboard (`beacon pick`) | Any OS, any terminal; ⌘K opens it in iTerm2, `beacon config pick-key` binds a key of your own |
| Raise a session's window (`beacon pick`'s ↵, a dashboard card, the tab stack's `[ go ]`) | macOS + iTerm2 |
| Always-on `serve` service | launchd (macOS), systemd (Linux); run `serve` yourself on Windows |

### On Windows or a non-iTerm terminal

1. Install the plugin (see [Install](#install)). The hooks populate session state on any platform.
2. Run `beacon serve` and open `http://127.0.0.1:8787/` in a browser.

That's the full sessions view: the bundled dashboard, plus `beacon wip` and `beacon watch` at the shell, and the status panel shows above the prompt in every session. The tab painting needs iTerm2 and is skipped automatically.

## Sessions view (any terminal)

`wip` / `watch` / `serve` read every beacon session's state and paint no pane, so they need no iTerm2 and run anywhere Python 3 does.

- **`beacon wip`**: a snapshot of active work streams, grouped by the [tack](https://github.com/chris-peterson/tack) route each session is bound to. `--json` emits the machine-readable payload; `--since` / `--all` set the window.
- **`beacon watch`**: a live, in-place view with the most-recently-active session on top, so a pane that starts working rises to the head. `q` to quit. Use it to scan your own sessions.
- **`beacon serve`**: a bundled reference dashboard served at `http://127.0.0.1:8787/`, with its data at `/wip.json` (loopback only). Open the URL in any browser to see your sessions. The page polls `/wip.json` and renders one card per session. It also accepts three mutating actions the dashboard drives: `POST /focus` raises a session's iTerm2 window when its card is clicked, `POST /forget` deletes a session's state when you dismiss a timed-out card (the `beacon forget <hash>` verb does the same from the CLI), and `POST /open` presses a session's web or code button from the tab stack, which reads each tile from `GET /panel/<hash>`. To keep it always running, see [the always-on service](#always-on-serve-service-optional) below.

  The bundled dashboard (`dashboard/index.html`) is a self-contained starting point: no build, no dependencies. Clone and restyle it, or point your own dashboard at the same `/wip.json` + `/panel` + `/focus` + `/forget` + `/open` contract; both work from any browser regardless of the session's terminal.

Each session record carries an `icon` field so a dashboard can show the project's favicon and tell work streams apart at a glance. beacon finds the icon from the project's own files (`docs/favicon.svg`, a root `favicon.*`, the web-framework `public/` / `static/` roots, …). A local icon is served alongside the payload at `/icon/<hash>` (so it needs the live `serve` endpoint); an `http(s)` icon URL is passed through and loads from any origin. The field is `null` when a project ships no icon.

## Always-on serve service (optional)

If an external dashboard polls `serve`, run it under your init system so it survives reboots and restarts on crash. This is opt-in and not part of `/beacon:install-beacon`:

```bash
beacon serve install      # launchd agent (macOS) / systemd user unit (Linux)
beacon serve status       # is it installed and running?
beacon serve uninstall    # tear it down
```

The unit runs `beacon serve` via the `~/.local/bin/beacon` wrapper, so a plugin upgrade that refreshes the wrapper keeps the service working. It also records the state dir `serve install` resolved, since a service starts without your shell's environment: after changing `$BEACON_DATA_DIR` or `$XDG_STATE_HOME`, run `beacon serve install` again. The state files stay the source of record; `serve` re-reads them per request, so the service can restart between two polls without the dashboard noticing.

### Running a dashboard on another origin

`serve` answers loopback origins and the built-in public dashboard (`https://chris-peterson.github.io`). A dashboard served from anywhere else (your own GitLab Pages or Cloudflare Pages host, say) is refused until you allow its origin:

```
beacon config origins add https://your-dashboard.example
```

`beacon config origins` lists what's allowed, and `remove` takes one off. The list lives under `focus_origins` in `~/.config/beacon/config.json`, and it covers the whole service: polling `/wip.json`, expanding a card (`/turn/<hash>`), the project icons, the tab stack's status panels (`/panel/<hash>`) and their web and code buttons (`/open`), and the focus and dismiss buttons. `serve` reads it at startup, so restart it after a change (`beacon serve install` restarts the always-on unit). The config persists across reinstalls.

The default is closed because the payload carries each session's most recent turn (your prompts and Claude's replies, across every session on the machine), and `serve install` keeps the listener up all day. An unlisted page gets a `403`, and so does a request naming a non-loopback host in its `Host` header, whatever origin it claims. The bundled dashboard at `http://127.0.0.1:8787/` is same-origin and needs none of this.

## In iTerm2: per-pane painting

On macOS with iTerm2, beacon also paints each session's state onto its own pane: the **tab**, labeled with the project over its task, colored by what Claude is doing and marked with a glyph for the phase you declared. Inside the pane, the [status panel](/statusline) shows the declared mode as a ribbon in any terminal; the pane background stays your own profile's. The [sessions view](#sessions-view-any-terminal) gathers every session into one browser view; per-pane painting puts the state *on the pane*, so a glance across split panes or a row of tabs tells you which session needs you.

**⌘K** at a zsh prompt opens [`beacon pick`](/cli?id=beacon-pick), and ↵ on a session raises its window. `beacon layout` adds the app-wide key binding that sends ⌘K to the shell, in place of Clear Buffer, which stays in the Edit menu.

See **[Layout](/iterm/layout)** for the anatomy and the tab states.

## Install

```bash
claude plugin marketplace add chris-peterson/claude-marketplace
claude plugin install beacon@chris-peterson
```

Then, inside a Claude Code session, bootstrap everything around the plugin:

```text
/beacon:install-beacon
```

The commands above install the Claude plugin (hooks, slash commands, ambient rules, scripts). These populate session state on any platform, so the sessions view works as soon as the plugin is installed. `/beacon:install-beacon` then bootstraps the `beacon` CLI wrapper on `$PATH` and zsh tab completion. The [status panel](/statusline) needs no install step: it loads with the plugin. An install from beacon 2.x also takes back the `statusLine` it wrote to `~/.claude/settings.json`, since the panel now draws those lines.

On macOS with iTerm2, `install` additionally sets up the per-pane painting: the shell `source` line and the `beacon` iTerm2 dynamic profile, removing the per-mode profiles a 2.x install wrote. iTerm2 reloads the profile live, so every step completes in place: no restart, and no prefs that need iTerm2 quit. Off iTerm2 (Linux, or a macOS terminal without iTerm.app), those steps are skipped automatically and `install` points you at the sessions view.

To keep `serve` running for an external dashboard, install the always-on service separately (see [Always-on serve service](#always-on-serve-service-optional)).

## Verify

In a fresh tab:

```bash
beacon show         # resolved project / task, the declared mode + note, and the activity
beacon <TAB>        # subcommands with descriptions
```

Then run `claude` in that tab and type any prompt:

- the tab shows Claude's status: orange while Claude is working, blue with a ringed dot when it's waiting for you, and green when the turn ends, turning gray once you've typed. Under the legacy [tab look](/iterm/layout?id=tab-look) the tab is amber while Claude works, gray when the turn ends, and red when Claude is waiting for you
- `/beacon:pause "checking lunch options"` parks the session and puts your note on line 2 of the tab, where the task would be, plus the dashboard and a purple ribbon atop the status panel; sending the next prompt clears both
- `beacon release "v2.5.0"` marks the tab with a `🚀` and puts a launch-sky ribbon atop the status panel; the tab *color* keeps reporting what Claude is doing, so a release that needs you still shows it

## Usage

The label and mode commands paint the pane's tab. Color reports what Claude is doing; a mode adds a glyph beside the name. Here's what each one produces, drawn in the legacy [tab look](/iterm/layout?id=tab-look):

<!--
  Bespoke command→tab figure in the spec palette (COLOR_PALETTE), same
  idioms as the .sessions figure above and the .pf- / .pal- ones on /iterm/layout and /palette.
  Replaces the generic animated session player; the play-by-play it showed still
  lives in plugin.yml's suite.examples (read by the marketplace hub).
-->
<style>
.cmdfig {
  --ground: #21222c; --panel: #282a36; --line: rgba(139,233,253,0.14);
  --fg: #f8f8f2; --muted: #b8bed6; --faint: #9599a8;
  --idle: #8b8fa0; --working: #ffb86c; --blocked: #ff5555; --paused: #6272a4; --cyan: #8be9fd;
  --mono: "JetBrains Mono", ui-monospace, "SF Mono", Menlo, monospace;
  margin: 1.3rem 0 1.6rem;
  padding: 0.4rem 1.15rem;
  border: 1px solid var(--line);
  border-radius: 14px;
  background: linear-gradient(180deg, #262735, var(--ground));
  box-shadow: inset 0 1px 0 rgba(255,255,255,0.035), 0 22px 54px -24px rgba(0,0,0,0.6);
}
.cf-row { display: grid; grid-template-columns: minmax(0, 1fr) 1.4rem minmax(0, 1.15fr); align-items: center; gap: 0.65rem 0.9rem; padding: 0.9rem 0; }
.cf-row + .cf-row { border-top: 1px solid rgba(139,233,253,0.09); }
@media (max-width: 560px) {
  .cf-row { grid-template-columns: 1fr; justify-items: start; gap: 0.4rem; }
  .cf-arrow { display: none; }
}
.cf-cmd {
  font: 500 0.8rem/1.5 var(--mono) !important;
  color: var(--cyan) !important;
  background: linear-gradient(rgba(139,233,253,0.08), rgba(139,233,253,0.08)), var(--ground) !important;
  border: 1px solid var(--line);
  padding: 0.4em 0.6em !important;
  border-radius: 7px;
  white-space: normal !important;
  overflow-wrap: break-word;
}
.cf-arrow { color: var(--faint); font: 400 1.05rem/1 var(--mono); text-align: center; }
.cf-out { display: flex; flex-direction: column; gap: 0.22rem; min-width: 0; }
.cf-tab { display: inline-flex; flex-direction: column; align-self: flex-start; font: 700 1.05rem/1.3 var(--mono); white-space: nowrap; border-radius: 6px; padding: 0.15rem 0.6rem; }
.cf-tab .t { font-weight: 400; color: var(--muted); font-size: 0.85em; padding-left: 0.85em; }
.cf-tab.ready { color: var(--idle); background: color-mix(in srgb, var(--idle) 18%, transparent); box-shadow: inset 0 0 0 1px color-mix(in srgb, var(--idle) 32%, transparent); }
.cf-tab.blocked { color: var(--blocked); background: color-mix(in srgb, var(--blocked) 18%, transparent); box-shadow: inset 0 0 0 1px color-mix(in srgb, var(--blocked) 32%, transparent); }
.cf-tab.paused { color: var(--paused); background: color-mix(in srgb, var(--paused) 18%, transparent); box-shadow: inset 0 0 0 1px color-mix(in srgb, var(--paused) 32%, transparent); }
.cf-cap { font: 400 0.78rem/1.4 var(--mono); color: var(--muted); }
</style>

<div class="cmdfig">
  <div class="cf-row">
    <code class="cf-cmd">beacon set task perms</code>
    <span class="cf-arrow">→</span>
    <span class="cf-out">
      <span class="cf-tab ready">widgets<span class="t">perms</span></span>
      <span class="cf-cap">labeled, neutral gray while idle</span>
    </span>
  </div>
  <div class="cf-row">
    <code class="cf-cmd">(Claude hits a permission prompt)</code>
    <span class="cf-arrow">→</span>
    <span class="cf-out">
      <span class="cf-tab blocked">widgets<span class="t">perms</span></span>
      <span class="cf-cap">the tab goes red: Claude needs you</span>
    </span>
  </div>
  <div class="cf-row">
    <code class="cf-cmd">/beacon:pause "lunch"</code>
    <span class="cf-arrow">→</span>
    <span class="cf-out">
      <span class="cf-tab ready">⏸ widgets<span class="t">perms</span></span>
      <span class="cf-cap">parked: a ⏸ on the tab, a purple ribbon in the panel</span>
    </span>
  </div>
  <div class="cf-row">
    <code class="cf-cmd">beacon release "v2.5.0"</code>
    <span class="cf-arrow">→</span>
    <span class="cf-out">
      <span class="cf-tab blocked">🚀 widgets<span class="t">perms</span></span>
      <span class="cf-cap">shipping <em>and</em> blocked on you: both, at once</span>
    </span>
  </div>
</div>

Inside Claude Code there is one slash command, for the one thing you park by hand:

```text
/beacon:pause "out for lunch"                # the next prompt resumes it
```

Everything else is the CLI, which you can run from a Claude prompt with `!`. It costs no model turn, so it lands the instant you hit return:

```bash
beacon show                                  # resolved project / task, mode + note, activity
beacon set task perms                        # label the unit of work
beacon release "v2.5.0"                      # any mode: release/retro/done/pause, with a note
beacon resume                                # drop the overrides and leave the mode
beacon clear task                            # clear just the task override
```

The modes are mostly entered *for* you (a release flow sets `beacon release`, and a retro sets `beacon retro` and then `beacon done`), so you rarely type them yourself.

Every command, with its flags and what each one is for, is on the [CLI reference](/cli), recorded from `beacon --help` itself, so it says what the binary you have installed accepts.

### Claude Code's own `/rename` and `/color`

If reaching for beacon's own commands feels heavier than the built-ins, beacon also picks up Claude Code's native slash commands:

- **`/rename <label>`** becomes the session's `task`. It's shorthand for `beacon task`, folded into the same label slot, so the two are peers: whichever you set most recently wins (above the PR-title/branch fallbacks). It shows on the tab, under the project, and in the sessions view. beacon reads the name from the session transcript, which Claude Code writes ahead of the session registry, so the label lands even where Claude Code reports that the registry update didn't, the case where it warns that *other* sessions may keep showing the old name. Where the label you typed is already held by another live session, Claude Code settles on a different one and beacon folds the settled name.
- **`/color <name>`** is surfaced in the sessions view (a swatch on the dashboard card) as your own tag. It does **not** repaint the tab: that color stays the idle / working / blocked status light.
- Claude Code's auto-generated title is the weakest `task` fallback, so a session you never labeled still shows a readable headline.

## Tack integration (optional)

beacon has a soft dependency on [tack](https://github.com/chris-peterson/tack), a CLI for tracking AI-assisted development work. When `tack` is on `$PATH`, beacon names each session's project by tack's repo label, the shortest name unique among the repos tack knows, so two checkouts that share a basename read apart. When a tack route is bound to the session, beacon asks tack for that route's most relevant URL, and the status panel's link points at it instead of the bare project URL.

The dependency is **soft**: if tack isn't installed or no route is bound to the session, beacon probes the forge directly (`gh pr list --head <branch>` on github hosts, `glab mr list --source-branch <branch>` on gitlab hosts) and uses the first open PR/MR it finds. This catches the common case where you've pushed an MR but never ran `tack link add`. If the forge has nothing either (or neither CLI is installed), beacon falls through to a branch URL or the bare project URL. No configuration on any path.

The status panel's web button opens the repo's project page on every path. Prefer Linear, Jira, GitHub Issues, or a custom provider? Point it at any command you like (see [the panel's buttons](/statusline?id=the-buttons)).

### Turning a reaction off

beacon acts on what anchor and tack announce in a session's tool output: the change request on the status panel, the work it delivered, the review that marks the tab, and the tack route that names the session. Each reaction has a git config switch, on unless set to `false`:

```
git config --global beacon.subscribe.anchor false                    # everything anchor announces
git config --global beacon.subscribe.tack false                      # tack's route binding
git config --global beacon.subscribe.anchor.release-created false    # one announcement
```

The per-announcement names are `<plugin>.<entity>-<event>`: for anchor, `cr-created`, `cr-updated`, `cr-merged`, `issue-created`, `release-created`, `attention-requested`, and `attention-released`; for tack, `session-started` and `session-ended`. `cr-created` and `cr-updated` announce the same change request, so turn off `beacon.subscribe.anchor` rather than one of the pair. beacon reads the switch in the repository the tool ran in, so a value set without `--global` applies to that repository alone and wins there.

## Standalone (no tack, no recipes)

beacon works on its own. The hooks set the fields they can observe (project, branch, and the idle / working / blocked status color) without any other tooling. The one thing they can't observe is *what each session is working on*, the recall context that makes the sessions view worth a glance.

To fill that gap standalone, beacon ships an ambient rule (`rules/keep-session-labeled.md`, emitted into context at session start) that has Claude keep the session's `task` label current as the work focus shifts. So the sessions view stays meaningful even with no tack route bound and no recipe nudging Claude to label the pane. When tack *is* tracking the work, the rule defers to it: tack supplies the route and the rule leaves the beacon task alone, so the two don't fight.

## Upgrade

Third-party Claude Code marketplaces have auto-update **off by default**. Either:

- **Enable auto-update once** via `/plugin` → Marketplaces → `chris-peterson` → Enable auto-update. Future releases install on the next session start.
- **Or update manually** with `claude plugin update beacon@chris-peterson`.

After every upgrade, re-run `/beacon:install-beacon`. Plugin upgrades change the version-pinned cache path; both the `source` line in `.zshrc` and the wrapper at `~/.local/bin/beacon` hardcode that path at install time and need to be rewritten to point at the new version. Run it as the slash command, not `beacon install` from the shell: the stale wrapper would re-install itself from the version it already names, while the slash command runs from the new plugin root. The `SessionStart` hook compares the path each installed entry point reaches against the current plugin root on every session start, and nudges you when one no longer reaches it.

Coming from 2.x? [What's new in 3.0](/whats-new) lists what changed and what to check. Confirm what's installed: `beacon --version`. See [`CHANGELOG.md`](https://github.com/chris-peterson/beacon/blob/main/CHANGELOG.md) for release notes.

## Uninstall

```text
/plugin uninstall beacon
```

If you set up the [always-on serve service](#always-on-serve-service-optional), tear it down first: `beacon serve uninstall`.

To fully clean up the shell side, also delete these from `~/.zshrc`:

```zsh
fpath=(~/.zsh/completions $fpath)         # only if no other tool relies on it
source ".../beacon/shell/beacon.zsh"      # beacon: project · branch · status badging
```

And `rm ~/.zsh/completions/_beacon ~/.local/bin/beacon`.

## Architecture

beacon ships as three deliverables with a hard boundary between them:

| ID | What | Form |
|:---|:---|:---|
| D1 | Behavioral spec | [SPEC.md](/spec) |
| D2 | `beacon-iterm` CLI | A stateless executable that emits iTerm2 escape sequences |
| D3 | `beacon` Claude Code plugin | Hooks, slash commands, ambient rule, COR resolver, shell integration |

D3 invokes D2 for every iTerm2 surface change. D2 has no Claude awareness: it can be used from any caller, which keeps the seam clean for future render-target CLIs (`beacon-tmux`, etc.) or driver plugins.

## License

MIT.
