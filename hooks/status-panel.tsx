import type { EngineInterface, Register } from 'claude-code'

// The branch's color by its sync state (#20): the default branch recedes, a feature branch reads by how it sits against its upstream.
const BRANCH_HUE: Record<string, string> = { default: '#8d98c4', clean: '#8be9fd', diverged: '#f1fa8c', untracked: '#ffb86c' }
// THEME-03's action hues: one for the project page, one for the editor.
const WEB_HUE = '#8be9fd'
const CODE_HUE = '#ff79c6'
// The pair reads left to right as near to far: the editor on this directory (`code .`, the command it runs), then the project page out on the web.
// `beacon open-url`'s exit when the directory names several pages, listed on stdout (OPEN_URL_CHOOSE).
const OPEN_URL_CHOOSE = 3
// The order toggle is a view setting, not an action, so it takes the tree's own gray (STATUSLINE_TREE_SGR) rather than an action hue.
const ORDER_HUE = '#9e9e9e'
// Which way the tree grows from its base: down in merge order, up drawn top first.
const ORDER_GLYPH: Record<string, string> = { merge: '↓', top: '↑' }
// The slab's text over a mode's `band` hue, which MODE_SPECS keeps dark so one light foreground reads on every mode; the hint color carries the note, a step below the names and the task.
const RIBBON_TEXT = '#f8f8f2'
const RIBBON_HINT = '#bfbfd0'
// The clear button's text: the ribbon's own, since every other hue already names an action or a state (THEME-03).
const CLEAR_HUE = RIBBON_TEXT
// A button's chip with no mode: a step above the terminal's ground, so the label reads as a control at rest.
const CHIP_GROUND = '#343746'

// A button's chip on the slab: the band lifted toward white, so it stays one family with the mode's hue.
function lift(hex: string, by = 0.18): string {
  const n = parseInt(hex.slice(1), 16)
  const ch = (shift: number) => {
    const v = (n >> shift) & 0xff
    return Math.round(v + (255 - v) * by).toString(16).padStart(2, '0')
  }
  return `#${ch(16)}${ch(8)}${ch(0)}`
}

// Terminal cells a short label takes, so the mode's label and the project can share a column: an emoji past U+1F000 (💤 🚀 🏁) takes two, a variation selector none.
function cells(text: string): number {
  let n = 0
  for (const ch of text) {
    const cp = ch.codePointAt(0)!
    n += cp === 0xfe0f ? 0 : cp >= 0x1f000 ? 2 : 1
  }
  return n
}

// What changes without an event in this session (a push from a shell, a forge read landing) shows within this.
const POLL_MS = 15_000
const TIMEOUT_MS = 5_000

type Mode = {
  name: string
  note: string | null
  glyph: string
  /** The word Claude Code's footer of modes shows (`paused`). */
  label: string
  /** The ribbon's hue; null for a mode that marks itself by its glyph alone. */
  band: string | null
  /** The note with its emphasis as SGR, for the ribbon. */
  note_line: string | null
} | null
type Head = {
  project: string | null
  settling?: boolean
  task: string | null
  branch: string | null
  mode: Mode
  color_state: string | null
  anchor_cwd: string | null
  /** The ahead/behind glyphs (`↑2↓1`), empty when in step or untracked. */
  branch_sync: string
  branch_slot: 'default' | 'clean' | 'diverged' | 'untracked' | null
  branch_url: string | null
  /** The project page's host by name (`github`); null with no remote, which leaves the web button off. */
  forge: string | null
  /** STATUS-08: each button's text, its configured `label` or beacon's default (`code .`, `web →`). */
  code_label: string
  web_label: string
  /** STATUS-11: the links the session was given with `beacon link`, in the order they were set. */
  links?: { label: string; url: string; emoji: string }[]
  /** STATUS-04: a held review, drawn as the slab's first row; null with none. */
  review?: { glyph: string; label: string; band: string; target: string; href: string | null } | null
  /** STATUS-01's lines, with their SGR and OSC-8 sequences. */
  lines: string[]
  /** STATUS-03: which way the lines draw a tree, `merge` or `top`; null when they draw none, which leaves the toggle off. */
  stack_order?: 'merge' | 'top' | null
  /** The index in `lines` of the first tree's top line, where the toggle sits. */
  stack_order_line?: number | null
}
type Style = { bold?: boolean; dim?: boolean; italic?: boolean; strike?: boolean; color?: string }
type Run = { text: string; style: Style }
type Segment = Run | { href: string; label: string; runs: Run[] }

let head: Head | null = null
let statusLines: Segment[][] = []
let lastError = ''
let collapsed = false

// An SGR, or an OSC 8 opening (a URL) or closing (empty) a link.
const TOKEN = /\x1b\[([0-9;]*)m|\x1b\]8;;([^\x07\x1b]*)(?:\x07|\x1b\\)/g
// The SGR colors the status line uses, as the Dracula hexes the rest of the band draws in.
const ANSI: Record<string, string> = {
  '31': '#ff5555', '32': '#50fa7b', '33': '#f1fa8c', '34': '#bd93f9',
  '35': '#ff79c6', '36': '#8be9fd', '37': '#f8f8f2', '90': '#6272a4',
}

// xterm's 256-color cube and gray ramp, for the roles the status line sets past the 16 ANSI colors (THEME-04).
function xterm256(n: number): string | undefined {
  if (n < 16 || n > 255) return undefined
  const hex = (v: number) => v.toString(16).padStart(2, '0')
  if (n >= 232) {
    const v = 8 + 10 * (n - 232)
    return `#${hex(v)}${hex(v)}${hex(v)}`
  }
  const step = [0, 95, 135, 175, 215, 255]
  const i = n - 16
  return `#${hex(step[Math.floor(i / 36)]!)}${hex(step[Math.floor(i / 6) % 6]!)}${hex(step[i % 6]!)}`
}

function withSgr(style: Style, params: string): Style {
  let next = { ...style }
  const codes = (params === '' ? '0' : params).split(';')
  for (let i = 0; i < codes.length; i++) {
    const code = codes[i]!
    if (code === '0') next = {}
    else if (code === '1') next.bold = true
    else if (code === '2') next.dim = true
    else if (code === '22') next.bold = next.dim = false
    else if (code === '3') next.italic = true
    else if (code === '23') next.italic = false
    else if (code === '9') next.strike = true
    else if (code === '29') next.strike = false
    else if (code === '39') delete next.color
    else if (code === '38' && codes[i + 1] === '5') {
      const color = xterm256(Number(codes[i + 2]))
      if (color) next.color = color
      i += 2
    } else if (ANSI[code]) next.color = ANSI[code]
  }
  return next
}

// The status line's own styling carries through: its roles (a CR bold, an issue dim, a delivery struck green) are the contract, not ours to restate.
function segmentsOf(line: string): Segment[] {
  const out: Segment[] = []
  let style: Style = {}
  let link: { href: string; runs: Run[] } | null = null
  let at = 0
  const emit = (text: string) => {
    if (text === '') return
    const run = { text, style: { ...style } }
    if (link) link.runs.push(run)
    else out.push(run)
  }
  const close = () => {
    if (link) out.push({ href: link.href, label: link.runs.map(r => r.text).join(''), runs: link.runs })
    link = null
  }
  for (const m of line.matchAll(TOKEN)) {
    emit(line.slice(at, m.index))
    at = m.index! + m[0].length
    if (m[1] !== undefined) style = withSgr(style, m[1])
    else if (m[2]) link = { href: m[2], runs: [] }
    else close()
  }
  emit(line.slice(at))
  close()
  return out
}

// Unstyled text stays dim, as the band drew all of it before: the styled roles are what should stand out.
const styleOf = (s: Style) => ({
  bold: s.bold,
  italic: s.italic,
  dimColor: s.dim || (!s.bold && !s.color && !s.strike),
  strikethrough: s.strike,
  color: s.color,
})

// How soon the panel reads again while the pane's state is still an ended session's (STATUS-06), and how many times.
const SETTLE_MS = 1_000
const SETTLE_TRIES = 10

// The whole hook env, so beacon keys on the session its hooks key on (the pane's ITERM_SESSION_ID, or CLAUDE_CODE_SESSION_ID).
async function beacon($: EngineInterface, args: string[], options: { stdin?: string; timeoutMs?: number } = {}) {
  const env = await $.process.hookEnv()
  return $.process.run(['python3', `${env.CLAUDE_PLUGIN_ROOT}/scripts/beacon`, ...args], {
    env,
    stdin: options.stdin,
    timeoutMs: options.timeoutMs ?? TIMEOUT_MS,
  })
}

// STATUS-06: the head row and the status lines under it, from one process. Read while collapsed too: the footer's mode label still shows.
// It names the session asking: after a `/clear` the pane's state is the ended session's until the fresh start's hook wipes it.
// The root is where the session started, which a shell `cd` doesn't move: an ended session's project is drawn only if it started there too.
async function refresh($: EngineInterface, settle = SETTLE_TRIES): Promise<void> {
  try {
    const row = await beacon($, ['status-panel', '--session', await $.session.id(), '--root', await $.session.root()])
    head = row.exitCode === 0 && row.stdout.trim() !== '' ? (JSON.parse(row.stdout) as Head) : null
    statusLines = (head?.lines ?? []).map(segmentsOf)
    lastError = ''
    $.ui.invalidate('ui.render')
    // The new session's first hook is still running; its state lands in moments, not at the next poll.
    if (head?.settling && settle > 0) $.clock.after(SETTLE_MS, () => void refresh($, settle - 1))
  } catch (err) {
    lastError = String(err)
  }
}

// `open-code` / `open-url` resolve the command beacon-side, since a hooks module's process has no login PATH.
async function openWith($: EngineInterface, verb: 'open-code' | 'open-url'): Promise<void> {
  const dir = head?.anchor_cwd
  if (!dir) {
    $.ui.toast('beacon: no working directory resolved for this session.', { timeoutMs: 4000 })
    return
  }
  const r = await beacon($, [verb, dir], { timeoutMs: 25_000 })
  if (verb === 'open-url' && r.exitCode === OPEN_URL_CHOOSE) return choosePage($, dir, r.stdout)
  if (r.exitCode !== 0) $.ui.toast(`beacon: ${(r.stderr || r.stdout).trim()}`, { timeoutMs: 4000 })
}

// STATUS-10: the same `/clear` as typing it. Mid-turn, Claude Code queues it until the session is idle.
async function clearSession($: EngineInterface): Promise<void> {
  try {
    await $.command.run({ command: 'clear' })
  } catch (err) {
    $.ui.toast(`beacon: /clear did not run: ${err instanceof Error ? err.message : String(err)}`, { timeoutMs: 4000 })
  }
}

// STATUS-08: the clones below name several pages (`~/src`, one forge a folder), so the press asks which; the dialog takes four, most clones first.
async function choosePage($: EngineInterface, dir: string, listed: string): Promise<void> {
  const all = listed.split('\n').map(l => l.trim()).filter(l => l !== '')
  const pages = all.slice(0, 4)
  const label = (url: string) => url.replace(/^https?:\/\//, '')
  let answer: string
  try {
    answer = await $.ui.ask('Which page should the web button open?', { header: 'Web page', options: pages.map(label) })
  } catch {
    return // dismissed
  }
  // Typed under Other, a page past the first four still counts.
  const page = all.find(url => label(url) === answer.trim() || url === answer.trim())
  if (!page) {
    $.ui.toast(`beacon: no page ${answer.trim()} among the clones below ${dir}`, { timeoutMs: 4000 })
    return
  }
  const r = await beacon($, ['open-url', dir, '--choose', page], { timeoutMs: 25_000 })
  if (r.exitCode !== 0) $.ui.toast(`beacon: ${(r.stderr || r.stdout).trim()}`, { timeoutMs: 4000 })
}

// The order is the user's, in their config, so every session's panel follows it on its next read; this one redraws at once.
async function toggleOrder($: EngineInterface): Promise<void> {
  const r = await beacon($, ['config', 'stack-order', 'toggle'])
  if (r.exitCode !== 0) $.ui.toast(`beacon: ${(r.stderr || r.stdout).trim()}`, { timeoutMs: 4000 })
  await refresh($)
}

// Uncollapsed, the band catches up at once rather than at the next poll.
function setCollapsed($: EngineInterface, value: boolean): void {
  if (value === collapsed) return
  collapsed = value
  if (!collapsed) void refresh($)
}

export const register: Register = on => {
  head = null
  statusLines = []
  collapsed = false

  on('session.start', async ($, e, next) => {
    const r = await next(e)
    void refresh($)
    $.clock.every(POLL_MS, () => void refresh($))
    return r
  })
  // A `/clear` starts no session for the module, so the panel reads afresh once the engine has moved on to the new one.
  on('session.end', async ($, e, next) => {
    const r = await next(e)
    if (e.reason === 'clear') void refresh($)
    return r
  })
  on('turn.start', async ($, e, next) => {
    const r = await next(e)
    void refresh($)
    return r
  })
  on('turn.complete', async ($, e, next) => {
    const r = await next(e)
    void refresh($)
    return r
  })
  // The declared mode beside Claude Code's own (`memory paused`), so it reads with the band collapsed.
  on('ui.render', { component: 'SessionMode' }, ($, e, next) => {
    const label = head?.mode?.label
    if (!label || e.props.modes.includes(label)) return next(e)
    return next({ ...e, props: { ...e.props, modes: [...e.props.modes, label] } })
  })

  on('ui.render', { component: 'AbovePrompt' }, ($, e, next) => {
    setCollapsed($, e.props.isCollapsed)
    if (e.props.hasSurvey) return next(e)
    const { Box, Text, Button, Link } = $.ui.resolve(e)

    // A task derived from the branch, and a link labeled with it, all name one thing: say it once, as the link.
    const links = new Map<string, string>()
    for (const segs of statusLines) for (const s of segs) if ('href' in s && !links.has(s.label)) links.set(s.label, s.href)
    const parts = [...new Set([head?.project, head?.branch, head?.task].filter((p): p is string => !!p))]
    const used = new Set(parts.filter(p => links.has(p)))
    const kept = statusLines
      .map((segs, at) => ({ at, segs: segs.filter(s => !('href' in s && used.has(s.label))) }))
      .filter(({ segs }) => segs.some(s => 'href' in s || s.text.replace(/[\s·]/g, '') !== ''))
    const rest = kept.map(k => k.segs)
    // A session that has written no state yet (its first hook still running) draws nothing, rather than saying so.
    if (parts.length === 0 && rest.length === 0) return next(e)

    // STATUS-09: a declared mode turns the whole panel into one slab of its hue, so any terminal shows the mode as a surface rather than a line.
    // Every Text on it names the hue too: one drawn without it shows the terminal's ground through the slab.
    // STATUS-04: a held review's label sits above the mode's, as its glyph leads the tab, and the slab takes its hue.
    const mode = head?.mode
    const review = head?.review ?? null
    const band = review?.band ?? mode?.band ?? undefined
    // The task is the session's headline, so on the slab it takes the names' color and the default branch recedes behind it.
    const taskColor = band ? RIBBON_TEXT : undefined
    const labels = [review ? `${review.glyph} ${review.label}` : null, mode?.band ? `${mode.glyph} ${mode.label}` : null].filter((l): l is string => !!l)
    // One gutter column holds the project and, under it, the review's and mode's labels, so the branch and a note start together.
    const column = Math.max(cells(parts[0] ?? ''), ...labels.map(cells))
    // A mode with no band of its own (retro) keeps its glyph ahead of the project, so the gutter starts past it.
    const headGlyph = mode?.glyph && !mode.band ? mode.glyph : null
    const gutter = (headGlyph ? cells(headGlyph) + 2 : 0) + column
    // The ahead/behind glyphs first, in the branch's color; linked only when it has an upstream to open.
    // It never shrinks: squeezed, a branch wraps mid-name onto a second row. The task beside it truncates instead.
    const branchOf = (p: string) => {
      const text = <Text backgroundColor={band} color={BRANCH_HUE[head?.branch_slot ?? ''] ?? undefined}>{head?.branch_sync ? `${head.branch_sync} ${p}` : p}</Text>
      const href = links.get(p) ?? head?.branch_url
      return <Box key="branch" flexShrink={0}>{href ? <Link href={href}>{text}</Link> : text}</Box>
    }

    // Plain, so the terminal draws no brackets of its own: the chip is the whole control, and under the pointer it inverts as one block in the button's hue.
    // The label carries a cell of padding each side, so the inverted block doesn't hug the text.
    const chip = band ? lift(band) : CHIP_GROUND
    // No hotkey: one answers only once ctrl+x tab has moved the focus into the band, and a plain button prints it as `w:` outside the chip.
    const chipOf = (key: string, text: string, color: string, onPress: () => void) => (
      <Button key={key} plain label={text} onPress={onPress}>
        <Text color={color} backgroundColor={chip}>{` ${text} `}</Text>
      </Button>
    )
    const button = (key: string, text: string, color: string, verb: 'open-url' | 'open-code') =>
      chipOf(key, text, color, () => void openWith($, verb))

    // The editor and the page only once the anchor is known: before it, a press could only answer that there is no directory.
    // Docked at the end of the head row, the panel's top right, so they hold one place whatever the slab carries under it.
    const opens = !head?.anchor_cwd ? [] : [
      button('code', head.code_label, CODE_HUE, 'open-code'),
      ...(head.forge ? [button('web', head.web_label, WEB_HUE, 'open-url')] : []),
    ]
    // STATUS-11: the session's own links, ahead of the buttons. Links rather than chips, since each is only a page: the terminal can show, copy, and open it.
    const given = (head?.links ?? []).map((l, i) => (
      <Box key={`link-${i}`} flexShrink={0}><Link href={l.url}><Text color={WEB_HUE} backgroundColor={band}>{`${l.emoji} ${l.label}`}</Text></Link></Box>
    ))
    const actions = given.length + opens.length === 0 ? [] : [
      <Box key="actions" flexDirection="row" gap={2} flexShrink={0}>
        {[...given, ...opens]}
      </Box>,
    ]

    // One run of a line, drawn as a link of its own when it sits in one: its words truncate, which a link holding several runs can't do for one of them.
    const runOf = (key: string, run: Run, href?: string) => {
      const linked = (text: string) => href ? <Link href={href}>{text}</Link> : text
      // The spacing never shrinks: a ` · ` or a title's leading space squeezed to nothing runs one ref into the next title.
      const fixed = (k: string, text: string) => <Box key={k} flexShrink={0}><Text {...styleOf(run.style)} backgroundColor={band}>{linked(text)}</Text></Box>
      if (!/[\p{L}\p{N}]/u.test(run.text)) return [fixed(key, run.text)]
      const [, before = '', body = '', after = ''] = /^(\s*)([\s\S]*?)(\s*)$/.exec(run.text) ?? []
      return [
        ...(before ? [fixed(`${key}-b`, before)] : []),
        <Text key={key} {...styleOf(run.style)} backgroundColor={band} wrap="truncate-end">{linked(body)}</Text>,
        ...(after ? [fixed(`${key}-a`, after)] : []),
      ]
    }
    const lineOf = (segs: Segment[], i: number) => segs.flatMap((s, j) => {
      const key = `sl-${i}-${j}`
      if (!('href' in s)) return runOf(key, s)
      // The ref (`!45`) leads its link and never shrinks: squeezed, it wraps mid-token onto a second row. The title after it truncates instead.
      const [ref, ...title] = s.runs
      if (!ref) return []
      return [
        <Box key={key} flexShrink={0}><Link href={s.href}><Text {...styleOf(ref.style)} backgroundColor={band} wrap="truncate-end">{ref.text}</Text></Link></Box>,
        ...title.flatMap((r, k) => runOf(`${key}-${k}`, r, s.href)),
      ]
    })
    const treeLine = kept.findIndex(k => k.at === head?.stack_order_line)
    const treeRow = head?.stack_order && treeLine >= 0 ? treeLine : -1
    // The order toggle, in the cells left of the tree's top line: an arrow for which way the tree grows from its base, so it reads as how the tree is drawn.
    const toggle = head?.stack_order ? (
      <Button key="order" plain label={ORDER_GLYPH[head.stack_order] ?? '↕'} onPress={() => void toggleOrder($)}>
        <Text color={ORDER_HUE} backgroundColor={band}>{ORDER_GLYPH[head.stack_order] ?? '↕'}</Text>
      </Button>
    ) : null
    // Beside the labels: the review's target, then the mode's note, each pairing with the label at its index.
    const noted = [
      // The target is the question the review answers (which changeset, which CR), so it wraps rather than truncating.
      ...(review ? [[<Text key="rv-t" backgroundColor={band} color={RIBBON_HINT}>{review.href ? <Link href={review.href}>{review.target}</Link> : review.target}</Text>]] : []),
      ...(mode?.band && mode.note_line ? [segmentsOf(mode.note_line).flatMap((s, i) => 'href' in s ? [] : [
        <Text key={`rb-${i}`} backgroundColor={band} color={s.style.bold ? RIBBON_TEXT : RIBBON_HINT} bold={s.style.bold} italic={s.style.italic} wrap="truncate-end">{s.text}</Text>,
      ])] : []),
    ]
    // STATUS-10: only in `done`, since a press throws the conversation away unasked: in any other mode it could land mid-task.
    // It follows the note as the next step, away from the head row's buttons: docked under `web`, two chips of one ground fused into one block.
    const clear = mode?.name === 'done' ? chipOf('clear', '/clear', CLEAR_HUE, () => void clearSession($)) : null
    // The gap between the gutter and the target or note is two cells, as on the head row. The mode's label is the last, so its row takes the button.
    const hung = labels.map((label, i) => {
      const note = noted[i] ?? []
      const button = i === labels.length - 1 ? clear : null
      return (
        <Box key={`g-${i}`} flexDirection="row">
          <Box width={gutter} flexShrink={0}><Text backgroundColor={band} color={RIBBON_TEXT} bold>{label}</Text></Box>
          <Box minWidth={2} flexShrink={0} />
          <Box flexDirection="row" flexShrink={1}>{note}</Box>
          {button ? [<Box key="clear-at" flexShrink={0} marginLeft={note.length > 0 ? 2 : 0}>{button}</Box>] : []}
        </Box>
      )
    })
    // The status lines hang a short indent from the panel's edge rather than from the project's column, so a long project leaves the titles their width.
    // Two cells in, then two for the toggle on the tree's top line and blank on every other, so every line starts in one column.
    const listed = rest.map((segs, i) => (
      <Box key={`s-${i}`} flexDirection="row" paddingLeft={2}>
        <Box minWidth={2} flexShrink={0}>{i === treeRow && toggle ? [toggle] : []}</Box>
        <Box flexDirection="row" flexShrink={1}>{lineOf(segs, i)}</Box>
      </Box>
    ))
    const below = [...hung, ...listed]

    return (
      <Box flexDirection="column" paddingRight={5} marginTop={1}>
        {/* The slab's top and bottom edges are whole rows of its background, not half-block glyphs (▄ ▀): a terminal draws a glyph a few
            pixels narrower than it fills a background cell, so glyph edges leave the ground showing at the slab's corners. */}
        <Box flexDirection="column" backgroundColor={band} paddingX={band ? 1 : 0} paddingY={band ? 1 : 0}>
          <Box flexDirection="row" justifyContent="space-between" gap={2}>
            <Box flexDirection="row" gap={2} flexShrink={1}>
              {headGlyph ? [<Text key="glyph" backgroundColor={band}>{headGlyph}</Text>] : []}
              {parts.map((p, i) =>
                // No activity here: the band only ever shows the session in front of you, whose spinner and prompts already say it.
                i === 0
                  ? <Box key="p-0" width={column} flexShrink={0}><Text backgroundColor={band} bold>{p}</Text></Box>
                  : p === head?.branch
                    ? branchOf(p)
                    : links.has(p)
                      ? <Link key={`p-${i}`} href={links.get(p)!}><Text backgroundColor={band} color={taskColor} wrap="truncate-end">{p}</Text></Link>
                      : <Text key={`p-${i}`} backgroundColor={band} color={taskColor} wrap="truncate-end">{p}</Text>,
              )}
            </Box>
            {actions}
          </Box>
          {below}
        </Box>
        {lastError === '' ? [] : [<Text key="err" color="#ff5555" wrap="truncate-end">{lastError}</Text>]}
      </Box>
    )
  })
}
