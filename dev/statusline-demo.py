#!/usr/bin/env python3
"""Render the status panel's lines (STATUS-01, STATUS-03) for a set of
invented sessions, through beacon's own `_status_lines`. A scenario with a
head draws the whole panel under it, on the mode's slab (STATUS-09) when the
scenario declares a mode that has one.

    python3 dev/statusline-demo.py          print every scenario in this terminal
    python3 dev/statusline-demo.py --shots  regenerate docs/images/statusline-*.png

Each scenario seeds a throwaway data dir and runs the renderer against it, so
nothing reads or writes your real beacon state, and nothing on the page comes
from a real session: the projects, titles, and the gitlab.example.com host are
invented. The screenshots are the same ANSI output drawn by headless Google
Chrome (`npx playwright screenshot --channel chrome`, so Playwright downloads
no browser of its own), with the SGR attributes the status line uses mapped
to CSS.
"""

from __future__ import annotations

import argparse
import contextlib
import html
import importlib.machinery
import importlib.util
import io
import os
import re
import subprocess
import sys
import tempfile
from pathlib import Path
from unittest import mock

REPO = Path(__file__).resolve().parent.parent
DOCS_IMAGES = REPO / "docs" / "images"
PLAYWRIGHT = "playwright@1.64.0"
FORGE = "https://gitlab.example.com/meridian"
SESSION_START = "2026-01-05T09:00:00+00:00"
LANDED = "2026-01-05T11:30:00+00:00"
COLUMNS = 96


def mr(project: str, n: int) -> str:
    return f"{FORGE}/{project}/-/merge_requests/{n}"


def issue(project: str, n: int) -> str:
    return f"{FORGE}/{project}/-/issues/{n}"


def release(project: str, tag: str) -> str:
    return f"{FORGE}/{project}/-/tags/{tag}"


# Each scenario is touched oldest first, as a session would touch it; the row
# renders newest first within a line.
SCENARIOS = {
    "single": dict(
        caption="one project, bare refs",
        touches=[
            (issue("storefront-web", 18), {}),
            (issue("storefront-web", 22), {}),
            (mr("storefront-web", 41), dict(title="PDP gallery redesign",
                                            closes=[issue("storefront-web", 18)])),
        ],
    ),
    "multi": dict(
        caption="two projects, named refs, blocked work gray",
        touches=[
            (mr("ledger-svc", 12), dict(title="double-entry migration")),
            (mr("checkout-api", 88), dict(title="idempotency keys for refunds",
                                          waits_on=[mr("ledger-svc", 12)])),
            (mr("storefront-web", 41), dict(title="PDP gallery redesign")),
        ],
    ),
    "stack": dict(
        caption="each CR built on the one above",
        touches=[
            (mr("design-system", 30), dict(title="extract color tokens")),
            (mr("design-system", 31), dict(title="theme provider",
                                           stacked_on=[mr("design-system", 30)])),
            (mr("design-system", 32), dict(title="dark mode toggle",
                                           stacked_on=[mr("design-system", 31)])),
        ],
    ),
    "merged": dict(
        caption="the stack's base merged",
        touches=[
            (mr("design-system", 30), dict(title="extract color tokens",
                                           state="merged", landed_at=LANDED)),
            (mr("design-system", 31), dict(title="theme provider",
                                           stacked_on=[mr("design-system", 30)])),
            (mr("design-system", 32), dict(title="dark mode toggle",
                                           stacked_on=[mr("design-system", 31)])),
        ],
    ),
    "release": dict(
        caption="release slab, shipped, open",
        head=dict(project="design-system", branch="release-3.1", branch_slot="clean", task="cut v3.1.0"),
        mode=("release", "cutting **v3.1.0**: waiting on the canary"),
        touches=[
            (mr("design-system", 32), dict(title="dark mode toggle",
                                           state="merged", landed_at=LANDED)),
            (mr("design-system", 34), dict(title="changelog for v3.1.0")),
        ],
    ),
    "done": dict(
        caption="done slab, shipped",
        head=dict(project="design-system", branch="main", branch_slot="default", task="dark mode rollout"),
        mode=("done", "handed off to on-call"),
        touches=[
            (release("design-system", "v3.1.0"), {}),
            (mr("design-system", 32), dict(title="dark mode toggle",
                                           state="merged", landed_at=LANDED)),
        ],
    ),
    "retro": dict(
        caption="no slab: the glyph leads the head row and the note",
        head=dict(project="design-system", branch="main", branch_slot="default", task="dark mode rollout"),
        mode=("retro", "writing up the *dark mode* rollout"),
        touches=[
            (release("design-system", "v3.1.0"), {}),
        ],
    ),
    "paused": dict(
        caption="slab, shipped, open",
        head=dict(project="design-system", branch="dark-mode-toggle", branch_slot="clean", task="theme rollout"),
        mode=("pause", "waiting on **design review** before the toggle lands"),
        touches=[
            (release("design-system", "v3.1.0"), {}),
            (mr("design-system", 30), dict(title="extract color tokens",
                                           state="merged", landed_at=LANDED)),
            (mr("design-system", 32), dict(title="dark mode toggle")),
        ],
    ),
}


def load_beacon(data_dir: Path):
    os.environ["BEACON_DATA_DIR"] = str(data_dir)
    os.environ["ITERM_SESSION_ID"] = "w0t0p0:STATUS-DEMO"
    # The shots draw the defaults, not whatever order the developer last toggled.
    os.environ["XDG_CONFIG_HOME"] = str(data_dir / "xdg-config")
    loader = importlib.machinery.SourceFileLoader("beacon_demo", str(REPO / "scripts" / "beacon"))
    spec = importlib.util.spec_from_loader("beacon_demo", loader)
    beacon = importlib.util.module_from_spec(spec)
    loader.exec_module(beacon)
    return beacon


def render(scenario: dict) -> tuple[dict | None, str]:
    """The declared mode (None in the dev cycle) and the status lines for one
    scenario, from a data dir that exists only for this call."""
    with tempfile.TemporaryDirectory(prefix="beacon-statusline-demo-") as tmp:
        beacon = load_beacon(Path(tmp))
        beacon.write_state("session_started_at", SESSION_START)
        if scenario.get("mode"):
            beacon.write_mode(*scenario["mode"])
        # The tack tier would shell out to `tack tree` for whatever route this
        # machine has bound; the demo has no route.
        with mock.patch.object(beacon, "_tack_landed_urls", return_value=set()):
            for url, record in scenario["touches"]:
                beacon._record_deliverable(beacon._deliverable_suffix(url), url,
                                           beacon._project_id_from_url(url))
                if record:
                    beacon._update_links(url, **record)
        mode = beacon._status_panel_mode()
        out = io.StringIO()
        with mock.patch.dict(os.environ, {"COLUMNS": str(COLUMNS)}), \
             mock.patch.object(beacon.sys, "stdin", io.StringIO("{}")), \
             contextlib.redirect_stdout(out):
            lines = beacon._status_lines(mode_note=not (mode and mode["band"]))
            sys.stdout.write("".join(line + "\n" for line in lines))
        return mode, out.getvalue()


# hooks/status-panel.tsx's constants, so the shots match what the panel draws.
RIBBON_TEXT = "#f8f8f2"
RIBBON_HINT = "#bfbfd0"
CHIP_GROUND = "#343746"
BRANCH_HUE = {"default": "#8d98c4", "clean": "#8be9fd"}
WEB_HUE = "#8be9fd"
CODE_HUE = "#ff79c6"
BUTTONS = (("code .", CODE_HUE), ("web →", WEB_HUE))
CLEAR_BUTTON = ("clear", RIBBON_TEXT)
GAP = 2


def _rgb(hexstr: str) -> str:
    h = hexstr.lstrip("#")
    return ";".join(str(int(h[i:i + 2], 16)) for i in (0, 2, 4))


def lift(hexstr: str, by: float = 0.18) -> str:
    """status-panel.tsx's `lift`: a button's chip on the slab."""
    h = hexstr.lstrip("#")
    return "#" + "".join(f"{round(v + (255 - v) * by):02x}" for v in (int(h[i:i + 2], 16) for i in (0, 2, 4)))


def offers_clear(mode: dict | None) -> bool:
    """Whether the panel draws `clear` at the end of its last row (STATUS-10)."""
    return bool(mode and mode["name"] == "done")


def cells(text: str) -> int:
    """status-panel.tsx's `cells`: an emoji past U+1F000 takes two."""
    return sum(0 if ch == "️" else 2 if ord(ch) >= 0x1F000 else 1 for ch in text)


def layout(head: dict | None, mode: dict | None, lines: str) -> dict:
    """The panel's geometry, as status-panel.tsx computes it: the mode's label
    and the project share one gutter column, so the branch, the note, and every
    status line start together; a mode with no band leads the head row with its
    glyph instead."""
    band = mode["band"] if mode else None
    labels = [f"{mode['glyph']} {mode['label']}"] if band else []
    glyph = mode["glyph"] if mode and not band else None
    column = max([cells(head["project"]) if head else 0, *map(cells, labels)])
    contents = ([mode["note_line"]] if band and mode["note_line"] else []) + lines.rstrip("\n").split("\n")
    return dict(band=band, labels=labels, glyph=glyph, column=column, contents=contents,
                gutter=(cells(glyph) + GAP if glyph else 0) + column if head else None,
                rows=[(labels[i] if i < len(labels) else "", contents[i] if i < len(contents) else "")
                      for i in range(max(len(labels), len(contents)))])


_SGR_RE = re.compile(r"\x1b\[[0-9;]*m|\x1b\]8;;[^\x07]*\x07")


def panel_ansi(head: dict | None, mode: dict | None, lines: str) -> str:
    """The panel in truecolor, for a look in this terminal: every reset
    re-applies the slab's hue, or the terminal's ground would show through."""
    g = layout(head, mode, lines)
    bg = f"\033[48;2;{_rgb(g['band'])}m" if g["band"] else ""
    fg = f"\033[38;2;{_rgb(RIBBON_TEXT)}m" if g["band"] else ""
    hint = f"\033[38;2;{_rgb(RIBBON_HINT)}m"
    pad = " " if g["band"] else ""
    width = COLUMNS - 5 - 2 * len(pad)

    def row(text: str) -> str:
        text = text.replace("\033[0m", "\033[0m" + bg)
        fill = width - cells(_SGR_RE.sub("", text))
        return f"{bg}{pad}{text}{bg}{' ' * max(fill, 0)}{pad}\033[0m\n"

    sep = " " * GAP
    if not head:
        return lines
    left = (f"{g['glyph']}{sep}" if g["glyph"] else "") + f"\033[1m{head['project']}\033[22m"
    left += " " * (g["column"] - cells(head["project"]))
    left += f"{sep}\033[38;2;{_rgb(BRANCH_HUE[head['branch_slot']])}m{head['branch']}\033[39m"
    left += f"{sep}{fg}{head['task']}\033[39m"
    chip = f"\033[48;2;{_rgb(lift(g['band']) if g['band'] else CHIP_GROUND)}m"
    right = sep.join(f"{chip}\033[38;2;{_rgb(c)}m {t} \033[0m{bg}" for t, c in BUTTONS)
    used = cells(_SGR_RE.sub("", left)) + cells(_SGR_RE.sub("", right))
    out = [row(left + " " * (width - used) + right)]
    for i, (label, content) in enumerate(g["rows"]):
        if content is g["contents"][0] and g["band"] and mode["note_line"]:
            content = hint + content.replace("\033[1m", "\033[1m" + fg).replace("\033[22m", "\033[22m" + hint)
        gutter = f"{fg}\033[1m{label}\033[22m" + " " * (g["gutter"] - cells(label))
        line = f"{gutter}{sep}{content}\033[0m"
        if offers_clear(mode) and i == len(g["rows"]) - 1:
            text, hue = CLEAR_BUTTON
            button = f"{chip}\033[38;2;{_rgb(hue)}m {text} \033[0m"
            line += " " * (width - cells(_SGR_RE.sub("", line)) - cells(_SGR_RE.sub("", button))) + button
        out.append(row(line))
    edge = row("") if g["band"] else ""
    return edge + "".join(out) + edge


def note_html(note_line: str) -> str:
    """The note on the slab: its bold runs in the names' color, the rest a step below."""
    out, bold = [], False
    for m in _TOKEN_RE.finditer(note_line):
        if m.group(1) is not None:
            bold = {"1": True, "22": False}.get(m.group(1), bold)
        elif not m.group(0).startswith("\x1b]"):
            weight = "font-weight:bold;" if bold else ""
            out.append(f'<span style="{weight}color:{RIBBON_TEXT if bold else RIBBON_HINT}">'
                       f'{html.escape(m.group(0))}</span>')
    return "".join(out)


def panel_html(head: dict | None, mode: dict | None, lines: str) -> str:
    g = layout(head, mode, lines)
    if not head:
        return f'<pre>{ansi_to_html(lines.rstrip(chr(10)))}</pre>'
    band = g["band"]
    task_color = f"color:{RIBBON_TEXT}" if band else ""
    chip = lift(band) if band else CHIP_GROUND
    lead = f'<span>{html.escape(g["glyph"])}</span>' if g["glyph"] else ""
    buttons = "".join(f'<span class="chip" style="background:{chip};color:{c}"> {html.escape(t)} </span>'
                      for t, c in BUTTONS)
    head_row = (f'<div class="head"><div class="left">{lead}'
                f'<b style="width:{g["column"]}ch">{html.escape(head["project"])}</b>'
                f'<span style="color:{BRANCH_HUE[head["branch_slot"]]}">{html.escape(head["branch"])}</span>'
                f'<span style="{task_color}">{html.escape(head["task"])}</span></div>'
                f'<div class="left">{buttons}</div></div>')
    rows = []
    for i, (label, content) in enumerate(g["rows"]):
        body = note_html(content) if i == 0 and band and mode["note_line"] else ansi_to_html(content)
        button = ""
        if offers_clear(mode) and i == len(g["rows"]) - 1:
            text, hue = CLEAR_BUTTON
            button = f'<span class="chip" style="margin-left:auto;background:{chip};color:{hue}"> {text} </span>'
        rows.append(f'<div class="row"><b class="gutter" style="width:{g["gutter"]}ch;color:{RIBBON_TEXT}">'
                    f'{html.escape(label)}</b><span>{body}</span>{button}</div>')
    style = f' style="background:{band}"' if band else ""
    return f'<div class="panel{" slab" if band else ""}"{style}>{head_row}{"".join(rows)}</div>'


# The attributes the status line emits, as CSS. Colors approximate a dark
# terminal theme; 38;5;141 is the mode note's 256-color purple.
_SGR_ON = {"1": ("font-weight", "bold"), "2": ("opacity", "0.6"), "3": ("font-style", "italic"),
           "9": ("text-decoration", "line-through")}
_SGR_OFF = {"22": ("font-weight", "opacity"), "23": ("font-style",), "29": ("text-decoration",)}
_COLORS = {"32": "#5fd75f", "36": "#4fd1d9", "37": "#d0d0d0", "90": "#808080",
           "38;5;61": "#8787d7", "38;5;141": "#af87ff"}
_TOKEN_RE = re.compile(r"\x1b\]8;;[^\x07]*\x07|\x1b\[([0-9;]*)m|[^\x1b]+")


def ansi_to_html(text: str) -> str:
    style: dict[str, str] = {}
    out = []
    for m in _TOKEN_RE.finditer(text):
        token = m.group(0)
        if token.startswith("\x1b]"):
            continue
        if m.group(1) is not None:
            code = m.group(1)
            if code in ("", "0"):
                style.clear()
            elif code in _COLORS:
                style["color"] = _COLORS[code]
            else:
                for part in code.split(";"):
                    if part in _SGR_ON:
                        key, value = _SGR_ON[part]
                        style[key] = value
                    elif part in _SGR_OFF:
                        for key in _SGR_OFF[part]:
                            style.pop(key, None)
                    elif part in _COLORS:
                        style["color"] = _COLORS[part]
            continue
        css = ";".join(f"{k}:{v}" for k, v in style.items())
        out.append(f'<span style="{css}">{html.escape(token)}</span>' if css else html.escape(token))
    return "".join(out)


PAGE = """<!doctype html>
<meta charset="utf-8">
<style>
  body {{ margin: 0; background: #1b1d23; }}
  .shot {{ padding: 14px 18px; background: #1b1d23; width: 724px;
           font: 14px/1.5 Menlo, "SF Mono", Consolas, monospace; color: #d0d0d0; }}
  .slab {{ padding: 21px 1ch; }}
  .head, .row, .left {{ display: flex; gap: 2ch; white-space: pre; }}
  .head {{ justify-content: space-between; }}
  .left > b, .gutter {{ display: inline-block; flex-shrink: 0; }}
  pre {{ margin: 0; font: inherit; }}
</style>
<div class="shot">{panel}</div>
"""


def shoot(name: str, rendered: tuple[dict | None, str], workdir: Path) -> Path:
    mode, lines = rendered
    head = SCENARIOS[name].get("head")
    page = workdir / f"{name}.html"
    page.write_text(PAGE.format(panel=panel_html(head, mode, lines)), encoding="utf-8")
    rows = (1 if head else 0) + len(layout(head, mode, lines)["rows"]) + (2 if mode and mode["band"] else 0)
    out = DOCS_IMAGES / f"statusline-{name}.png"
    subprocess.run(["npx", "-y", PLAYWRIGHT, "screenshot", "--channel", "chrome", "--viewport-size",
                    f"760,{28 + 21 * rows}", page.as_uri(), str(out)], check=True,
                   stdout=subprocess.DEVNULL)
    return out


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n", 1)[0])
    ap.add_argument("--shots", action="store_true",
                    help="write docs/images/statusline-<scenario>.png instead of printing")
    ap.add_argument("scenarios", nargs="*", metavar="scenario",
                    help=f"which to render (default: all of {', '.join(SCENARIOS)})")
    args = ap.parse_args()
    unknown = [n for n in args.scenarios if n not in SCENARIOS]
    if unknown:
        ap.error(f"unknown scenario {', '.join(unknown)}; choose from {', '.join(SCENARIOS)}")
    names = args.scenarios or list(SCENARIOS)
    if args.shots:
        with tempfile.TemporaryDirectory(prefix="beacon-statusline-shots-") as tmp:
            for name in names:
                print(shoot(name, render(SCENARIOS[name]), Path(tmp)).relative_to(REPO))
        return 0
    for name in names:
        print(f"\033[2m{name}: {SCENARIOS[name]['caption']}\033[0m")
        mode, lines = render(SCENARIOS[name])
        sys.stdout.write(panel_ansi(SCENARIOS[name].get("head"), mode, lines))
        print()
    return 0


if __name__ == "__main__":
    sys.exit(main())
