"""Behavior tests for scripts/beacon.

The plugin script has no .py extension, so we load it via importlib. Each test
gets a fresh DATA_DIR (tempdir) and a mocked `_cli` so we can assert which OSC
calls would have fired.
"""

from __future__ import annotations

import ast
import contextlib
import gzip
import importlib.machinery
import importlib.util
import io
import json
import os
import plistlib
import re
import shlex
import stat
import shutil
import subprocess
import sys
import tempfile
import time
import types
import unittest
from datetime import datetime
from pathlib import Path
from unittest import mock

REPO_ROOT = Path(__file__).resolve().parent.parent
BEACON_PATH = REPO_ROOT / "scripts" / "beacon"


def _load_beacon(data_dir: Path):
    os.environ["BEACON_DATA_DIR"] = str(data_dir)
    os.environ["CLAUDE_PLUGIN_ROOT"] = str(REPO_ROOT)
    os.environ["ITERM_SESSION_ID"] = "test-session"
    # The suite exercises the plugin as a Claude session's (hooks, in-session
    # commands); a plain shell's path is tested by removing this.
    os.environ["CLAUDE_CODE_SESSION_ID"] = "test-claude-session"
    # Keep the user config out of the run in both directions: the suite must not
    # read the developer's own `~/.config/beacon/config.json` (badge, focus
    # origins), and a hook under test records the data dir it was handed, which
    # would otherwise overwrite that developer's real pointer with a tempdir.
    os.environ["XDG_CONFIG_HOME"] = str(data_dir / "xdg-config")
    # Claude Code exports the terminal width to the commands it runs, so a suite
    # run from a session would otherwise fit every status line to that session.
    os.environ.pop("COLUMNS", None)
    sys.modules.pop("beacon", None)
    # The script has no .py extension, so spec_from_file_location can't infer
    # a loader. Construct a SourceFileLoader explicitly.
    loader = importlib.machinery.SourceFileLoader("beacon", str(BEACON_PATH))
    spec = importlib.util.spec_from_loader("beacon", loader)
    module = importlib.util.module_from_spec(spec)
    loader.exec_module(module)
    # A test that runs `main` must never adopt the developer's own pre-3.0
    # state into the run (§6.2).
    module.LEGACY_DATA_ROOT = data_dir / "no-legacy-installs"
    return module


def _uservar_emits(calls, slot):
    return [c for c in calls if c[:2] == ("uservar", slot)]


def _no_iterm_prefs(test: unittest.TestCase, beacon) -> None:
    """Keep the developer's own iTerm2 preferences out of a test: the profile
    write reads the default profile from them (§6.6)."""
    patcher = mock.patch.object(beacon, "_iterm_prefs", return_value={})
    patcher.start()
    test.addCleanup(patcher.stop)


# The install-time placeholder values a test renders the profile template with.
# Kept in one place so a new placeholder is added once rather than in each test
# that parses the profile — an unsubstituted `__BEACON_*__` still parses as JSON,
# so a missed one shows up as a puzzling string mismatch instead of an error.
PROFILE_SUBSTITUTIONS = {
    "__BEACON_SCRIPT__": "/x/scripts/beacon",
    "__BEACON_PYTHON__": "/x/python3",
    "__BEACON_WEB_LABEL__": "↖ web",
    "__BEACON_CODE_LABEL__": "↗ code",
}


def _render_profile_template(**overrides) -> dict:
    """The base profile as iTerm2 would load it — the template with every
    placeholder filled. Overrides replace a placeholder's value by its bare name
    (`web_label="↖ repo"`)."""
    raw = (REPO_ROOT / "iterm" / "profile.json.template").read_text(encoding="utf-8")
    values = dict(PROFILE_SUBSTITUTIONS)
    for name, value in overrides.items():
        values[f"__BEACON_{name.upper()}__"] = value
    for placeholder, value in values.items():
        raw = raw.replace(placeholder, value)
    return json.loads(raw)["Profiles"][0]


class BeaconTest(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.data_dir = Path(self._tmp.name)
        self.beacon = _load_beacon(self.data_dir)

        self.cli_calls: list[tuple] = []
        self.real_cli = self.beacon._cli
        patcher = mock.patch.object(
            self.beacon, "_cli",
            side_effect=lambda *args, **kwargs: self.cli_calls.append(args),
        )
        patcher.start()
        self.addCleanup(patcher.stop)
        _no_iterm_prefs(self, self.beacon)

        # The pane badge is opt-in and off by default (BADGE-15); these tests
        # exercise the render's badge-painting capability, so enable it here.
        # The default-off path has its own test (BadgeToggle).
        badge_patcher = mock.patch.object(self.beacon, "_badge_enabled", return_value=True)
        badge_patcher.start()
        self.addCleanup(badge_patcher.stop)

        # Pin resolved project to a known value so tests don't depend on git
        # state of the working tree they happen to run in.
        proj_patcher = mock.patch.object(
            self.beacon, "_project_name_at", return_value="acme/widget",
        )
        proj_patcher.start()
        self.addCleanup(proj_patcher.stop)

        # tack is a python startup per call; the suite must not depend on
        # whether the developer has it installed, or on what it knows.
        self.real_tack_repo_label = self.beacon._tack_repo_label
        label_patcher = mock.patch.object(
            self.beacon, "_tack_repo_label", return_value=None,
        )
        label_patcher.start()
        self.addCleanup(label_patcher.stop)

        remote_patcher = mock.patch.object(
            self.beacon, "p_git_remote", return_value="acme/widget",
        )
        remote_patcher.start()
        self.addCleanup(remote_patcher.stop)

        # The forge read is a detached process; a test must never start one.
        spawn_patcher = mock.patch.object(self.beacon, "_spawn_links_refresh")
        self.spawn_links_refresh = spawn_patcher.start()
        self.addCleanup(spawn_patcher.stop)

    def tearDown(self):
        self._tmp.cleanup()


class ApplyRepublishesBadgeText(BeaconTest):
    """BADGE-12: apply() must republish beacon_project when the resolved
    project value changes."""

    def test_change_emits_uservar(self):
        self.beacon.apply({
            **_base_state(), "project": "acme/widget",
        })
        self.cli_calls.clear()

        self.beacon.apply({
            **_base_state(), "project": "custom-label",
        })

        self.assertEqual(
            _uservar_emits(self.cli_calls, "beacon_project"),
            [("uservar", "beacon_project", "custom-label")],
        )

    def test_first_render_emits_beacon_project(self):
        # BADGE-02 (revised): the plugin is the sole writer of beacon_project.
        # First render MUST publish so CLI engagement (`beacon set project foo`
        # in an interactive shell with no prior render) lands on the badge.
        # The shell snippet no longer republishes from cwd, so without this
        # the badge stays empty until a project change occurs.
        self.beacon.apply({**_base_state(), "project": "acme/widget"})

        self.assertEqual(
            _uservar_emits(self.cli_calls, "beacon_project"),
            [("uservar", "beacon_project", "acme/widget")],
            "First render must publish beacon_project — plugin is sole writer",
        )

    def test_task_only_change_emits_beacon_task_not_beacon_project(self):
        self.beacon.apply({**_base_state(), "project": "acme/widget"})
        self.cli_calls.clear()

        self.beacon.apply({
            **_base_state(), "project": "acme/widget", "task": "different",
        })

        self.assertEqual(
            _uservar_emits(self.cli_calls, "beacon_project"), [],
            "Task change must not republish beacon_project",
        )
        self.assertEqual(
            _uservar_emits(self.cli_calls, "beacon_task"),
            [("uservar", "beacon_task", " · different")],
            "Task change must publish beacon_task with leading ' · ' separator",
        )

    def test_first_render_emits_empty_beacon_task_when_task_absent(self):
        self.beacon.apply({**_base_state(), "project": "acme/widget"})

        self.assertEqual(
            _uservar_emits(self.cli_calls, "beacon_task"),
            [("uservar", "beacon_task", "")],
            "First render with no task must emit empty beacon_task so the slot "
            "collapses cleanly in the badge format",
        )

    def test_first_render_emits_beacon_task_when_task_present(self):
        self.beacon.apply({
            **_base_state(), "project": "acme/widget", "task": "my work",
        })

        self.assertEqual(
            _uservar_emits(self.cli_calls, "beacon_task"),
            [("uservar", "beacon_task", " · my work")],
        )

    def test_unchanged_task_does_not_republish_beacon_task(self):
        self.beacon.apply({
            **_base_state(), "project": "acme/widget", "task": "stable",
        })
        self.cli_calls.clear()

        self.beacon.apply({
            **_base_state(), "project": "acme/widget", "task": "stable",
        })

        self.assertEqual(
            _uservar_emits(self.cli_calls, "beacon_task"), [],
            "Identical resolved task must not re-emit",
        )


class CmdSetPropagatesToBadge(BeaconTest):
    """Integration: `beacon set project X` must paint the badge, not just
    write override state."""

    def test_set_project_lands_on_badge(self):
        # Prime: simulate SessionStart's first render so `prev` is non-empty
        # (mirrors the real flow — _publish_anchor → render → apply)
        self.beacon.render()
        self.cli_calls.clear()

        args = mock.Mock(field="project", value=["acme-widget: perms"])
        self.beacon.cmd_set(args)

        emits = _uservar_emits(self.cli_calls, "beacon_project")
        self.assertEqual(emits, [("uservar", "beacon_project", "acme-widget: perms")])

    def test_clear_project_reverts_badge_to_derived(self):
        self.beacon.render()
        self.beacon.cmd_set(mock.Mock(field="project", value=["override"]))
        self.cli_calls.clear()

        self.beacon.cmd_clear(mock.Mock(field="project"))

        emits = _uservar_emits(self.cli_calls, "beacon_project")
        self.assertEqual(emits, [("uservar", "beacon_project", "acme/widget")])

    def test_set_task_emits_beacon_task_not_beacon_project(self):
        self.beacon.render()
        self.cli_calls.clear()

        args = mock.Mock(field="task", value=["my-task"])
        self.beacon.cmd_set(args)

        self.assertEqual(
            _uservar_emits(self.cli_calls, "beacon_project"), [],
            "set task must not republish beacon_project — only the task slot moved",
        )
        self.assertEqual(
            _uservar_emits(self.cli_calls, "beacon_task"),
            [("uservar", "beacon_task", " · my-task")],
            "set task must publish beacon_task so the badge shows the new value",
        )


class ApplyEmitsBaseProfileAndColor(BeaconTest):
    """RENDER-04 / §6.6: the first render switches into the base `beacon`
    profile and sets the badge format; for idle / working / blocked, state color is
    delivered by OSC badge-color/tab-color with no per-state profile, and no
    mode swaps one either (RENDER-05). Every render repaints
    the color, so a wipe beacon did not cause recovers on the next hook."""

    def test_first_render_switches_base_profile_and_sets_ready_color(self):
        self.beacon.apply({**_base_state(), "activity": "idle"})

        self.assertIn(("set-profile", "beacon"), self.cli_calls,
                      "First render must switch into the beacon profile")
        self.assertIn(("badge-color", self.beacon.COLOR_PALETTE["idle"]), self.cli_calls)
        self.assertIn(("tab-color", self.beacon._tab_hex("idle")), self.cli_calls)

    def test_status_transition_emits_color_not_profile(self):
        self.beacon.apply({**_base_state(), "activity": "idle"})
        self.cli_calls.clear()

        self.beacon.apply({**_base_state(), "activity": "working"})

        self.assertIn(("badge-color", self.beacon.COLOR_PALETTE["working"]), self.cli_calls)
        self.assertIn(("tab-color", self.beacon._tab_hex("working")), self.cli_calls)
        self.assertEqual(
            [c for c in self.cli_calls if c[0] == "set-profile"], [],
            "A state transition repaints via OSC color, never a profile switch",
        )

    def test_unchanged_state_still_repaints_color(self):
        self.beacon.apply({**_base_state(), "activity": "working"})
        self.cli_calls.clear()

        self.beacon.apply({**_base_state(), "activity": "working"})

        self.assertIn(("tab-color", self.beacon._tab_hex("working")), self.cli_calls,
                      "The color is re-emitted every render: beacon cannot see a "
                      "wipe it did not cause, so gating on the snapshot would "
                      "strand the tab unpainted")
        self.assertIn(("badge-color", self.beacon.COLOR_PALETTE["working"]), self.cli_calls)
        self.assertEqual(
            [c for c in self.cli_calls if c[0] == "set-profile"], [],
            "Identical logical state must not switch profiles",
        )


class WindowTitleSetName(BeaconTest):
    """TITLE-01..04: on a profile swap (including the first render, and every
    mode entry/exit that resets the name) beacon sets the session name to the
    interpolated badge template via set-name — but only for real iTerm sessions
    (an addressable GUID), single-sourced with the badge (BADGE_FORMAT). A
    non-swap state change leaves the name in place; a non-iTerm session gets
    none, and that is not an error. cmd_hook additionally re-asserts the name on
    the once-per-turn boundaries so the shell's backgrounded source-time
    set-name can't leave an engaged pane on the shell's project_full template."""

    def _set_iterm_id(self, value):
        p = mock.patch.dict(os.environ, {"ITERM_SESSION_ID": value})
        p.start()
        self.addCleanup(p.stop)

    def test_first_render_sets_name_to_badge_template(self):
        self._set_iterm_id("w0t0p0:ABC-123")
        self.beacon.apply({**_base_state(), "activity": "idle"})
        self.assertIn(
            ("set-name", "w0t0p0:ABC-123", self.beacon.TITLE_FORMAT),
            self.cli_calls,
            "first render (a swap) must set the session name to the badge template",
        )

    def test_a_pane_on_a_retired_profile_swaps_and_resets_name(self):
        # A pane an earlier install left on `beacon-dev` (or a mode profile)
        # swaps into `beacon` on its next render, and the swap resets the name.
        self._set_iterm_id("w0t0p0:ABC-123")
        self.beacon.apply({**_base_state(), "activity": "idle"})
        snap = self.beacon.read_state_json("resolved", {})
        self.beacon.write_state("resolved", json.dumps({**snap, "profile": "beacon-dev"}))
        self.cli_calls.clear()
        self.beacon.apply({**_base_state(), "activity": "idle"})
        self.assertIn(("set-profile", "beacon"), self.cli_calls)
        self.assertIn(
            ("set-name", "w0t0p0:ABC-123", self.beacon.TITLE_FORMAT),
            self.cli_calls,
            "a swap resets the session name, so it must be re-set (TITLE-04)",
        )

    def test_non_swap_render_leaves_name_alone(self):
        self._set_iterm_id("w0t0p0:ABC-123")
        self.beacon.apply({**_base_state(), "activity": "idle"})
        self.cli_calls.clear()
        self.beacon.apply({**_base_state(), "activity": "working"})  # ready→busy, no swap
        self.assertEqual(
            [c for c in self.cli_calls if c[0] == "set-name"], [],
            "a non-swap state change must not re-set the name — it persists",
        )

    def test_non_iterm_session_gets_no_title(self):
        self._set_iterm_id("claude-session:xyz")
        self.beacon.apply({**_base_state(), "activity": "idle"})
        self.assertEqual(
            [c for c in self.cli_calls if c[0] == "set-name"], [],
            "a synthesized claude-session id has no addressable surface — no set-name",
        )

    def test_a_turn_boundary_leaves_the_name_alone(self):
        # Engagement sets the name on its first render and no other writer
        # touches it (TITLE-04), so a turn spends no Apple Event on it.
        self._set_iterm_id("w0t0p0:ABC-123")
        self.beacon.apply({**_base_state(), "activity": "idle"})
        self.cli_calls.clear()
        for event, payload in (("UserPromptSubmit", {"prompt": "hi"}), ("Stop", {})):
            with mock.patch.object(sys, "stdin", io.StringIO(json.dumps(payload))):
                self.beacon.cmd_hook(mock.Mock(event=event))
        self.assertEqual([c for c in self.cli_calls if c[0] == "set-name"], [])

    def test_post_tool_use_reasserts_working(self):
        # HOOK-03a: a tool just returned and the agent is back to thinking, so
        # the activity write stands on its own — nothing else in the event
        # supplies it.
        args = mock.Mock(event="PostToolUse")
        with mock.patch.object(sys, "stdin", io.StringIO(json.dumps({"tool_name": "Bash"}))):
            self.beacon.cmd_hook(args)
        self.assertEqual(self.beacon.read_state("activity"), "working")

    def test_tool_hook_does_not_reassert_name(self):
        # PreToolUse/PostToolUse fire many times per turn; re-asserting there
        # would spawn an osascript each time (the NFR-perf reason TITLE-04 cites).
        self._set_iterm_id("w0t0p0:ABC-123")
        self.beacon.apply({**_base_state(), "activity": "working"})  # prime a snapshot
        self.cli_calls.clear()
        args = mock.Mock(event="PostToolUse")
        with mock.patch.object(sys, "stdin", io.StringIO(json.dumps({}))):
            self.beacon.cmd_hook(args)
        self.assertEqual(
            [c for c in self.cli_calls if c[0] == "set-name"], [],
            "a high-frequency tool hook must not re-assert the name",
        )


class ModesKeepThePane(BeaconTest):
    """RENDER-05 / BADGE-11: no mode paints the pane. Entering or leaving any
    mode swaps no profile; the mode reaches the tab as its glyph (TITLE-06) and
    the pane through the status panel's ribbon (STATUS-09)."""

    def test_no_mode_swaps_the_profile(self):
        for mode in self.beacon.MODES:
            with self.subTest(mode=mode):
                self.beacon.apply({**_base_state(), "activity": "idle", "task": "wiring"})
                self.cli_calls.clear()

                self.beacon.apply({**_base_state(), "mode": mode, "task": "wiring"})
                glyph = self.beacon.MODE_SPECS[mode]["glyph"]
                self.assertEqual([c for c in self.cli_calls if c[0] == "set-profile"], [])
                self.assertIn(("uservar", "beacon_title_prefix", f"{glyph} "), self.cli_calls,
                              f"{mode} must mark line 1 of the tab / OS window title")
                self.assertEqual(self.beacon.read_state_json("resolved", {}).get("profile"), "beacon")

                self.cli_calls.clear()
                self.beacon.apply({**_base_state(), "activity": "idle", "task": "wiring"})
                self.assertEqual([c for c in self.cli_calls if c[0] == "set-profile"], [])

    def test_non_mode_transitions_never_swap(self):
        self.beacon.apply({**_base_state(), "activity": "idle"})
        self.cli_calls.clear()

        self.beacon.apply({**_base_state(), "activity": "working"})
        self.beacon.apply({**_base_state(), "activity": "blocked"})

        self.assertEqual(
            [c for c in self.cli_calls if c[0] == "set-profile"], [],
            "idle / working / blocked (dev) stay OSC overlays on the base profile — no swap",
        )

class CallerBadge(BeaconTest):
    """BADGE-16: `badge` puts a caller's one line on the pane badge, in its own
    color when it names one, until `badge --clear`, whatever the BADGE-15
    toggle says."""

    def _badge(self, *text, color=None, clear=False):
        with mock.patch.object(self.beacon, "render"):
            self.beacon.cmd_badge(mock.Mock(text=list(text), color=color, clear=clear))

    def test_text_and_color_persist(self):
        self._badge("rig:", "web", color="#FF79C6")
        self.assertEqual(self.beacon.read_badge(), {"text": "rig: web", "color": "ff79c6"})

    def test_clear_removes_it(self):
        self._badge("rig")
        self._badge(clear=True)
        self.assertEqual(self.beacon.read_badge(), {})

    def test_a_bad_color_is_refused(self):
        with self.assertRaises(SystemExit):
            self._badge("rig", color="pink")
        self.assertEqual(self.beacon.read_badge(), {})

    def test_empty_text_is_refused(self):
        with self.assertRaises(SystemExit):
            self._badge()

    def test_the_text_is_one_line(self):
        self._badge("one\ntwo")
        self.assertNotIn("\n", self.beacon.read_badge()["text"])

    def test_it_paints_with_the_toggle_off(self):
        with mock.patch.object(self.beacon, "_badge_enabled", return_value=False):
            self.beacon.apply({**_base_state(), "activity": "idle"})
            self.cli_calls.clear()
            self.beacon.apply({**_base_state(), "activity": "working",
                               "badge": {"text": "rig", "color": "ff79c6"}})
        self.assertIn(("badge-format", "rig"), self.cli_calls)
        self.assertIn(("badge-color", "ff79c6"), self.cli_calls)

    def test_without_a_color_it_holds_a_neutral_gray(self):
        # A label, not a status: it doesn't follow the activity the tab reports.
        self.beacon.apply({**_base_state(), "activity": "working",
                           "badge": {"text": "rig"}})
        self.assertIn(("badge-color", self.beacon.COLOR_PALETTE["idle"]), self.cli_calls)
        self.assertNotIn(("badge-color", self.beacon.COLOR_PALETTE["working"]), self.cli_calls)

    def test_the_text_renders_verbatim(self):
        self.beacon.apply({**_base_state(), "badge": {"text": r"a\(user.x)"}})
        self.assertIn(("badge-format", r"a\\(user.x)"), self.cli_calls)

    def test_an_unchanged_badge_is_not_re_emitted(self):
        state = {**_base_state(), "badge": {"text": "rig"}}
        self.beacon.apply(state)
        self.cli_calls.clear()
        self.beacon.apply(state)
        self.assertFalse([c for c in self.cli_calls if c[0] == "badge-format"])

    def test_a_profile_swap_re_emits_it(self):
        self.beacon.apply({**_base_state(), "badge": {"text": "rig"}})
        snap = self.beacon.read_state_json("resolved", {})
        self.beacon.write_state("resolved", json.dumps({**snap, "profile": "beacon-dev"}))
        self.cli_calls.clear()
        self.beacon.apply({**_base_state(), "badge": {"text": "rig"}})
        self.assertIn(("badge-format", "rig"), self.cli_calls)

    def test_clearing_with_the_toggle_off_blanks_the_badge(self):
        with mock.patch.object(self.beacon, "_badge_enabled", return_value=False):
            self.beacon.apply({**_base_state(), "badge": {"text": "rig"}})
            self.cli_calls.clear()
            self.beacon.apply(_base_state())
        self.assertIn(("badge-format", ""), self.cli_calls)
        self.assertFalse([c for c in self.cli_calls if c[0] == "badge-color"])

    def test_clearing_with_the_toggle_on_restores_project_and_task(self):
        with mock.patch.object(self.beacon, "_badge_enabled", return_value=True):
            self.beacon.apply({**_base_state(), "badge": {"text": "rig"}})
            self.cli_calls.clear()
            self.beacon.apply(_base_state())
        self.assertIn(("badge-format", self.beacon.BADGE_FORMAT), self.cli_calls)

    def test_disengage_drops_it(self):
        self._badge("rig")
        self.beacon._disengage()
        self.assertEqual(self.beacon.read_badge(), {})

    def test_disengage_takes_its_text_off_the_pane(self):
        # The text is the format itself, not a var, so blanking the vars left
        # it painted on a pane beacon no longer manages.
        self._badge("rig")
        with mock.patch.object(self.beacon, "_badge_enabled", return_value=False):
            self.beacon._disengage()
        self.assertIn(("badge-format", ""), self.cli_calls)

    def test_disengage_leaves_an_unset_badge_alone(self):
        self.beacon._disengage()
        self.assertFalse([c for c in self.cli_calls if c[0] == "badge-format"])


class Reset(BeaconTest):
    """CMD-06: reset clears every surface `clear` does, then every state file."""

    def test_it_unpaints_the_pane_and_deletes_the_state(self):
        self.beacon.write_state("override.task", "x")
        self.beacon.write_state("latest_turn", "{}")
        self.beacon.cmd_reset(None)
        self.assertEqual(list(self.beacon.STATE_DIR.glob(f"{self.beacon.session_hash()}.*")), [])
        self.assertIn(("uservar", "beacon_project", ""), self.cli_calls)
        self.assertIn(("clear",), self.cli_calls)


class RetroMode(BeaconTest):
    """RENDER-05 / STATE-08: retro is a mode that leaves the pane alone, set via
    `retro`. It persists across a prompt and marks the tab with 📋; the project
    text never carries the glyph (BADGE-11)."""

    def test_retro_marks_the_tab_and_leaves_the_pane(self):
        self.beacon.apply({**_base_state(), "activity": "idle"})
        self.cli_calls.clear()

        self.beacon.apply({**_base_state(), "mode": "retro"})

        self.assertFalse([c for c in self.cli_calls if c[0] == "set-profile"],
                         "retro keeps the user's pane, so nothing swaps")
        self.assertFalse([c for c in self.cli_calls if c[0] == "badge-format"],
                         "retro puts nothing on the badge")
        self.assertIn(("uservar", "beacon_title_prefix", "📋 "), self.cli_calls,
                      "the mode's only cross-tab surface is its glyph")
        self.assertIn(("tab-color", self.beacon._tab_hex("idle")), self.cli_calls,
                      "the tab color reports activity, so an idle retro stays calm")

    def test_retro_badge_text_has_no_glyph(self):
        self.beacon.apply({**_base_state(), "mode": "retro"})
        self.assertEqual(
            _uservar_emits(self.cli_calls, "beacon_project"),
            [("uservar", "beacon_project", "acme/widget")],
            "the glyph rides the title prefix, never the badge text (BADGE-11)",
        )

    def test_retro_command_sets_mode_and_note_only(self):
        # A mode writes the mode. It used to also freeze project/task into
        # overrides, which auto-resume then kept forever.
        self.beacon.write_state("resolved", json.dumps({
            "project": "shown-proj", "project_provider": "git-remote",
            "task": "shown-task", "task_provider": "pr",
        }))
        self.beacon.cmd_retro(mock.Mock(note=["lessons", "learned"]))
        self.assertEqual(self.beacon.read_mode(), ("retro", "lessons learned"))
        self.assertIsNone(self.beacon.read_state("override.project"),
                          "entering a mode must not pin the identity")
        self.assertIsNone(self.beacon.read_state("override.task"))

    def test_retro_persists_across_prompt(self):
        # Auto-resume covers pause only; a returning prompt must not clear
        # retro.
        self.beacon.write_mode("retro")
        args = mock.Mock(event="UserPromptSubmit")
        with mock.patch.object(sys, "stdin", io.StringIO(json.dumps({"prompt": "next step"}))):
            self.beacon.cmd_hook(args)
        self.assertEqual(self.beacon.read_mode()[0], "retro",
                         "retro is a deliberate mode — it persists until cleared")

    def test_pause_survives_a_background_wake_up(self):
        # STATE-04: a finished background task waking the agent is not the
        # user returning, so the pause holds until a human prompt.
        self.beacon.write_mode("pause", "lunch")
        for prompt in ("<task-notification>done</task-notification>",
                       "<system-reminder>note</system-reminder>"):
            with self.subTest(prompt=prompt):
                with mock.patch.object(sys, "stdin", io.StringIO(json.dumps({"prompt": prompt}))):
                    self.beacon.cmd_hook(mock.Mock(event="UserPromptSubmit"))
                self.assertEqual(self.beacon.read_mode(), ("pause", "lunch"))
        with mock.patch.object(sys, "stdin", io.StringIO(json.dumps({"prompt": "back"}))):
            self.beacon.cmd_hook(mock.Mock(event="UserPromptSubmit"))
        self.assertEqual(self.beacon.read_mode()[0], "dev")


class DoneMode(BeaconTest):
    """STATE-09: done is the terminal "session complete, ready to hand off" mode,
    set via `done`. Like retro it freezes no identity, persists across a prompt,
    and carries no badge glyph; its cue is the status panel's ribbon. It
    additionally suppresses the task slot (STATE-12)."""

    def test_done_keeps_the_pane_and_marks_the_tab(self):
        self.beacon.apply({**_base_state(), "activity": "idle"})
        self.cli_calls.clear()

        self.beacon.apply({**_base_state(), "mode": "done"})

        self.assertEqual([c for c in self.cli_calls if c[0] == "set-profile"], [],
                         "done keeps the user's pane")
        self.assertIn(("uservar", "beacon_title_prefix", "🏁 "), self.cli_calls,
                      "the mode's only cross-tab surface is its glyph")
        self.assertIn(("tab-color", self.beacon._tab_hex("idle")), self.cli_calls,
                      "the tab color reports activity, so an idle done stays calm")

    def test_done_badge_has_no_glyph(self):
        self.beacon.apply({**_base_state(), "mode": "done"})
        self.assertEqual(
            _uservar_emits(self.cli_calls, "beacon_project"),
            [("uservar", "beacon_project", "acme/widget")],
            "done carries its cue in the status panel's ribbon, not a badge glyph",
        )

    def test_done_suppresses_task_keeps_project(self):
        # STATE-12: a done session shows its project alone — the task slot is
        # blanked at resolve time (even with a task override set), project kept.
        self.beacon.write_mode("done")
        self.beacon.write_state("override.project", "acme/widget")
        self.beacon.write_state("override.task", "shipping v2")
        r = self.beacon.resolve()
        self.assertEqual(r["task"], "", "done suppresses the task (STATE-12)")
        self.assertEqual(r["task_provider"], "done")
        self.assertEqual(r["project"], "acme/widget", "done keeps the project")

    def test_done_command_sets_status_without_freezing_identity(self):
        # Like retro (and unlike pause/STATE-03), done does not snapshot overrides.
        self.beacon.write_state("resolved", json.dumps({
            "project": "shown-proj", "project_provider": "git-remote",
            "task": "shown-task", "task_provider": "pr",
        }))
        self.beacon.cmd_done(mock.Mock(note=["handing", "off"]))
        self.assertEqual(self.beacon.read_mode()[0], "done")
        self.assertEqual(self.beacon.read_mode()[1], "handing off")
        self.assertIsNone(self.beacon.read_state("override.project"),
                          "entering a mode must not pin the identity")
        self.assertIsNone(self.beacon.read_state("override.task"))

    def test_done_persists_across_prompt(self):
        # STATE-04 auto-resume is paused-only; a returning prompt must not clear
        # done (a handed-off session stays complete until explicitly resumed).
        self.beacon.write_mode("done")
        args = mock.Mock(event="UserPromptSubmit")
        with mock.patch.object(sys, "stdin", io.StringIO(json.dumps({"prompt": "one more thing"}))):
            self.beacon.cmd_hook(args)
        self.assertEqual(self.beacon.read_mode()[0], "done",
                         "done is a deliberate terminal mode — it persists until cleared")


class TabAreaWeighting(BeaconTest):
    """TAB-04 — the tab paints the canonical hue under a per-state area weight,
    one table per iTerm2 tab style, because Minimal fills the whole tab with it and
    Compact blends it toward gray. Every other surface takes the hue at full
    strength. The weights are the legacy look's (TAB-05)."""

    def setUp(self):
        super().setUp()
        patcher = mock.patch.object(self.beacon, "_tab_look", return_value="legacy")
        patcher.start()
        self.addCleanup(patcher.stop)

    def test_every_tab_style_weights_every_color_state(self):
        for style, weights in self.beacon.TAB_MUTE.items():
            with self.subTest(style=style):
                self.assertEqual(set(weights), set(self.beacon.COLOR_PALETTE),
                                 "a state with no weight would paint the tab at full strength")

    def test_the_tab_styles_match_the_layouts_the_cli_recommends(self):
        iterm = _load_beacon_iterm()
        self.assertEqual(self.beacon.TAB_STYLES, iterm.TAB_STYLES)
        self.assertEqual(self.beacon.DEFAULT_TAB_STYLE, iterm.DEFAULT_TAB_STYLE)

    def test_the_weight_ladder_follows_urgency(self):
        # The point is contrast *between* states, so the order is the contract —
        # uniform dimming is what flattened the signal.
        for style, w in self.beacon.TAB_MUTE.items():
            with self.subTest(style=style):
                self.assertGreater(w["blocked"], w["working"])
                self.assertGreater(w["working"], w["idle"])

    def test_weighting_preserves_hue_and_saturation(self):
        # Scaling every channel by the same factor moves only HSV value. If a
        # weight ever reached hue, `blocked` would stop meaning red.
        for style, weights in self.beacon.TAB_MUTE.items():
            for state, weight in weights.items():
                with self.subTest(style=style, state=state), \
                        mock.patch.object(self.beacon, "_tab_style", return_value=style):
                    base = self.beacon.COLOR_PALETTE[state]
                    tab = self.beacon._tab_hex(state)
                    src = [int(base[i:i+2], 16) for i in (0, 2, 4)]
                    got = [int(tab[i:i+2], 16) for i in (0, 2, 4)]
                    for a, b in zip(src, got):
                        self.assertAlmostEqual(b, a * weight, delta=1)

    def test_regular_indents_both_label_lines_to_clear_the_pill_curve(self):
        # TITLE-06a: Regular's pill has a radius of half the tab's height, so
        # the label starts inside the curve without an extra indent.
        with mock.patch.object(self.beacon, "_tab_style", return_value="regular"), \
                mock.patch.object(self.beacon, "_load_config", return_value={}):
            self.beacon.apply({**_base_state(), "task": "ship it"})
        self.assertIn(("uservar", "beacon_title_prefix", "   " + self.beacon.DEV_TITLE_LEAD),
                      self.cli_calls)
        self.assertIn(("uservar", "beacon_task_nl", "\n     ship it"), self.cli_calls)

    def test_minimal_and_compact_keep_the_shipped_indents(self):
        self.assertEqual(self.beacon.TAB_LABEL_INDENT["minimal"], (0, 2))
        self.assertEqual(self.beacon.TAB_LABEL_INDENT["compact"], (0, 2))

    def test_the_config_overrides_each_line(self):
        with mock.patch.object(self.beacon, "_load_config",
                               return_value={"tab": {"indent": {"line-1": 1, "line-2": 4}}}):
            self.assertEqual(self.beacon._tab_indent(), (1, 4))
            self.beacon.apply({**_base_state(), "task": "ship it"})
        self.assertIn(("uservar", "beacon_task_nl", "\n    ship it"), self.cli_calls)

    def test_a_line_left_out_keeps_the_style_default(self):
        with mock.patch.object(self.beacon, "_load_config", return_value={"tab": {"indent": {"line-2": 4}}}):
            self.assertEqual(self.beacon._tab_indent(), (0, 4))

    def test_a_malformed_indent_is_logged_and_reads_as_the_default(self):
        for raw in ([0, 2], {"line-3": 1}, "3"):
            with self.subTest(raw=raw), \
                    mock.patch.object(self.beacon, "_load_config", return_value={"tab": {"indent": raw}}), \
                    mock.patch.object(self.beacon, "log_error") as logged:
                self.assertEqual(self.beacon._tab_indent(), self.beacon.TAB_LABEL_INDENT["minimal"])
                self.assertEqual(logged.call_args.args[0], "config.tab.indent")
        for n in ("1", 99, True):
            with self.subTest(n=n), \
                    mock.patch.object(self.beacon, "_load_config",
                                      return_value={"tab": {"indent": {"line-1": 1, "line-2": n}}}), \
                    mock.patch.object(self.beacon, "log_error") as logged:
                self.assertEqual(self.beacon._tab_indent(), (1, 2))
                self.assertEqual(logged.call_args.args[0], "config.tab.indent")

    def test_the_tab_style_comes_from_the_user_config(self):
        with mock.patch.object(self.beacon, "_load_config", return_value={"tab": {"style": "Compact"}}):
            self.assertEqual(self.beacon._tab_style(), "compact")
        with mock.patch.object(self.beacon, "_load_config", return_value={}):
            self.assertEqual(self.beacon._tab_style(), "minimal")

    def test_an_unknown_tab_style_is_logged_and_paints_the_default(self):
        with mock.patch.object(self.beacon, "_load_config", return_value={"tab": {"style": "tahoe"}}), \
                mock.patch.object(self.beacon, "log_error") as logged:
            self.assertEqual(self.beacon._tab_style(), "minimal")
        self.assertEqual(logged.call_args.args[0], "config.tab.style")
        self.assertIn(("config.tab.style"), self.beacon._DOCTOR_ADVICE)

    def test_a_tab_setting_that_is_not_an_object_is_logged(self):
        with mock.patch.object(self.beacon, "_load_config", return_value={"tab": "compact"}), \
                mock.patch.object(self.beacon, "log_error") as logged:
            self.assertEqual(self.beacon._tab_style(), "minimal")
        self.assertEqual(logged.call_args.args[0], "config.tab")
        self.assertIn("config.tab", self.beacon._DOCTOR_ADVICE)

    def test_the_tab_takes_the_weighted_hue(self):
        self.beacon.apply({**_base_state(), "activity": "blocked"})
        self.assertIn(("tab-color", self.beacon._tab_hex("blocked")), self.cli_calls)
        self.assertNotIn(("tab-color", self.beacon.COLOR_PALETTE["blocked"]),
                         self.cli_calls,
                         "the unweighted hue across a full-bleed tab is the defect")

    def test_the_badge_keeps_the_canonical_hue(self):
        # Small, and over terminal output — it wants full strength for the same
        # reason the tab cannot have it.
        with mock.patch.object(self.beacon, "_badge_enabled", return_value=True):
            self.beacon.apply({**_base_state(), "activity": "blocked"})
        self.assertIn(("badge-color", self.beacon.COLOR_PALETTE["blocked"]),
                      self.cli_calls)

    def test_an_unknown_state_falls_back_without_weighting(self):
        self.assertEqual(self.beacon._tab_hex("nonesuch"),
                         self.beacon._mute_hex(self.beacon.COLOR_PALETTE["idle"], 1.0))


class ModernTabLook(BeaconTest):
    """TAB-05 — the modern look paints a dark fill per state for Claude Code's
    status to read on, and HOOK-03f stops the idle timer turning an iTerm2 tab
    blocked."""

    def _contrast(self, a, b):
        def lum(h):
            def ch(v):
                v /= 255
                return v / 12.92 if v <= 0.03928 else ((v + 0.055) / 1.055) ** 2.4
            r, g, b_ = (int(h[i:i+2], 16) for i in (0, 2, 4))
            return 0.2126 * ch(r) + 0.7152 * ch(g) + 0.0722 * ch(b_)
        hi, lo = sorted((lum(a), lum(b)), reverse=True)
        return (hi + 0.05) / (lo + 0.05)

    def test_modern_is_the_default(self):
        with mock.patch.object(self.beacon, "_load_config", return_value={}):
            self.assertEqual(self.beacon._tab_look(), "modern")

    def test_every_color_state_has_a_modern_fill(self):
        self.assertEqual(set(self.beacon.MODERN_TAB_FILL), set(self.beacon.COLOR_PALETTE))

    def test_modern_fills_ignore_the_tab_style_weights(self):
        for style in self.beacon.TAB_STYLES:
            for state, fill in self.beacon.MODERN_TAB_FILL.items():
                with self.subTest(style=style, state=state), \
                        mock.patch.object(self.beacon, "_tab_style", return_value=style), \
                        mock.patch.object(self.beacon, "_tab_look", return_value="modern"):
                    self.assertEqual(self.beacon._tab_hex(state), fill)

    def test_claude_status_text_reads_on_its_fill(self):
        # The colors iTerm2 3.7.6 draws each status in (setStatusAndColors).
        text = {"idle": ["00d75f", "888888", "ff3b30"], "working": ["ff9500"],
                "blocked": ["5f87ff"]}
        for state, colors in text.items():
            fill = self.beacon.MODERN_TAB_FILL[state]
            for color in [*colors, "ffffff"]:
                with self.subTest(state=state, color=color):
                    self.assertGreaterEqual(self._contrast(fill, color), 3.3)

    def _notify(self, kind):
        args = mock.Mock(event="Notification")
        payload = json.dumps({"notification_type": kind})
        with mock.patch.object(sys, "stdin", io.StringIO(payload)):
            self.beacon.cmd_hook(args)

    def test_modern_drops_the_idle_prompt_in_an_iterm2_pane(self):
        self.beacon.write_state("iterm_session_id", "6E1F1C1A-0000-4000-8000-000000000001")
        with mock.patch.object(self.beacon, "_tab_look", return_value="modern"):
            self._notify("idle_prompt")
        self.assertNotEqual(self.beacon.read_state("activity"), "blocked")
        self.assertIsNone(self.beacon.read_state("pending-attention"))

    def test_modern_keeps_the_idle_prompt_outside_iterm2(self):
        with mock.patch.object(self.beacon, "_tab_look", return_value="modern"):
            self._notify("idle_prompt")
        self.assertEqual(self.beacon.read_state("activity"), "blocked")

    def test_legacy_keeps_the_idle_prompt_in_an_iterm2_pane(self):
        self.beacon.write_state("iterm_session_id", "6E1F1C1A-0000-4000-8000-000000000001")
        with mock.patch.object(self.beacon, "_tab_look", return_value="legacy"):
            self._notify("idle_prompt")
        self.assertEqual(self.beacon.read_state("activity"), "blocked")

    def test_modern_still_paints_a_permission_prompt(self):
        self.beacon.write_state("iterm_session_id", "6E1F1C1A-0000-4000-8000-000000000001")
        with mock.patch.object(self.beacon, "_tab_look", return_value="modern"):
            self._notify("permission_prompt")
        self.assertEqual(self.beacon.read_state("activity"), "blocked")


class ConfigCommand(BeaconTest):
    """CMD-32 — `beacon config` reads and changes the user config's settings, so
    switching tab style or allowing a dashboard origin needs no hand-edited JSON."""

    def setUp(self):
        super().setUp()
        self.config = self.data_dir / "cfg" / "config.json"
        patcher = mock.patch.object(self.beacon, "_config_file", return_value=self.config)
        patcher.start()
        self.addCleanup(patcher.stop)
        # The real offer audits this machine's iTerm2 prefs and can quit iTerm2;
        # LayoutRestartOffer covers it with the CLI stubbed.
        offer = mock.patch.object(self.beacon, "_offer_layout_restart")
        self.offered = offer.start()
        self.addCleanup(offer.stop)

    def _run(self, *argv):
        args = self.beacon.argparse.Namespace(setting=argv[0] if argv else None,
                                              values=list(argv[1:]))
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            self.beacon.cmd_config(args)
        return buf.getvalue()

    def _saved(self):
        return json.loads(self.config.read_text())

    def test_tab_style_is_written_and_other_keys_kept(self):
        self.config.parent.mkdir(parents=True)
        self.config.write_text(json.dumps({"badge": "on"}))
        out = self._run("tab.style", "Compact")
        self.assertEqual(self._saved(), {"badge": "on", "tab": {"style": "compact"}})
        self.assertNotIn("layout --write", out)
        self.assertEqual(self.offered.call_count, 1)
        self.assertEqual(self._run("tab.style").strip(), "compact")
        self.assertEqual(self.offered.call_count, 1, "reading a setting must not offer a restart")

    def test_each_layout_setting_offers_the_restart_instead_of_naming_layout_write(self):
        # #69: the restart is the only decision applying these involves, so
        # `config` asks it rather than pointing at a second command.
        for argv in (("pane-title-bar", "off"), ("pane-title-bar", "reset"),
                     ("tab.font-size", "18"), ("tab.font-size", "reset"),
                     ("tab.vertical-padding", "4"), ("tab.vertical-padding", "reset"),
                     ("tab.style", "regular"), ("tab", "reset")):
            with self.subTest(argv=argv):
                self.offered.reset_mock()
                out = self._run(*argv)
                self.offered.assert_called_once_with()
                self.assertNotIn("layout --write", out)

    def test_reading_or_a_refused_value_offers_nothing(self):
        for argv in (("pane-title-bar",), ("tab.font-size",), ("tab.vertical-padding",),
                     ("tab.style",), ("tab",)):
            with self.subTest(argv=argv):
                self._run(*argv)
        with self.assertRaises(SystemExit):
            self._run("tab.font-size", "99")
        self.offered.assert_not_called()

    def test_an_unknown_tab_style_is_refused(self):
        with self.assertRaises(SystemExit):
            self._run("tab.style", "tahoe")
        self.assertFalse(self.config.exists())

    def test_origins_are_normalized_and_deduplicated(self):
        self._run("origins", "add", "https://Dash.Example.com/")
        self._run("origins", "add", "https://dash.example.com")
        self.assertEqual(self._saved()["focus_origins"], ["https://dash.example.com"])
        self.assertIn("https://dash.example.com", self.beacon._allowed_origins())
        self._run("origins", "remove", "https://dash.example.com")
        self.assertEqual(self._saved()["focus_origins"], [])

    def test_a_malformed_origin_list_falls_back_to_the_built_ins(self):
        # WIP-18: serve reads this at startup, so a value it can't iterate
        # stopped the server instead of degrading.
        self.config.parent.mkdir(parents=True, exist_ok=True)
        self.config.write_text(json.dumps({"focus_origins": 5}))
        self.assertEqual(self.beacon._allowed_origins(),
                         set(self.beacon.BROWSER_ORIGIN_ALLOWLIST))
        self.assertEqual(self.beacon.read_error_log()[-1]["op"], "config.focus_origins")

    def test_an_origin_with_a_path_is_refused(self):
        # A browser's Origin header never carries a path, so a stored one would
        # match nothing.
        with self.assertRaises(SystemExit):
            self._run("origins", "add", "https://dash.example.com/app")

    def test_the_built_in_origin_cannot_be_removed(self):
        with self.assertRaises(SystemExit):
            self._run("origins", "remove", sorted(self.beacon.BROWSER_ORIGIN_ALLOWLIST)[0])

    def test_each_tab_indent_line_is_set_and_reset(self):
        self._run("tab.indent.1", "3")
        self._run("tab.indent.2", "5")
        self.assertEqual(self._saved()["tab"], {"indent": {"line-1": 3, "line-2": 5}})
        self._run("tab.indent.1", "reset")
        self.assertEqual(self._saved()["tab"], {"indent": {"line-2": 5}})
        self._run("tab.indent", "reset")
        self.assertNotIn("tab", self._saved())
        for bad in (("tab.indent.1", "x"), ("tab.indent.1", "13"), ("tab.indent", "3"),
                    ("tab.indent.2", "3", "5")):
            with self.subTest(bad=bad), self.assertRaises(SystemExit):
                self._run(*bad)

    def test_tab_font_size_is_set_reset_and_passed_to_the_layout(self):
        self.assertEqual(self.beacon._tab_font_size(), self.beacon.DEFAULT_TAB_FONT_SIZE)
        self._run("tab.font-size", "14")
        self.assertEqual(self._saved()["tab"], {"font_size": 14})
        self.assertEqual(self.beacon._layout_args()[2:4], ["--tab-font-size", "14"])
        self._run("tab.font-size", "reset")
        self.assertNotIn("tab", self._saved())
        for bad in (("tab.font-size", "x"), ("tab.font-size", "9"), ("tab.font-size", "31"),
                    ("tab.font-size", "14", "16")):
            with self.subTest(bad=bad), self.assertRaises(SystemExit):
                self._run(*bad)

    def test_tab_vertical_padding_is_set_reset_and_passed_to_the_layout(self):
        self.assertEqual(self.beacon._tab_vertical_padding(), 0)
        self._run("tab.vertical-padding", "12")
        self.assertEqual(self._saved()["tab"], {"vertical_padding": 12})
        self.assertEqual(self.beacon._layout_args()[-6:-4], ["--tab-vertical-padding", "12"])
        self._run("tab.vertical-padding", "20")
        self._run("tab.vertical-padding", "reset")
        self.assertNotIn("tab", self._saved())
        for bad in (("tab.vertical-padding", "x"), ("tab.vertical-padding", "-1"),
                    ("tab.vertical-padding", "21"), ("tab.vertical-padding", "4", "8")):
            with self.subTest(bad=bad), self.assertRaises(SystemExit):
                self._run(*bad)

    def test_a_malformed_vertical_padding_is_logged_and_reads_as_none(self):
        for raw in ("5", 21, -1, True):
            with self.subTest(raw=raw), \
                    mock.patch.object(self.beacon, "_load_config",
                                      return_value={"tab": {"vertical_padding": raw}}), \
                    mock.patch.object(self.beacon, "log_error") as logged:
                self.assertEqual(self.beacon._tab_vertical_padding(), 0)
                self.assertEqual(logged.call_args.args[0], "config.tab.vertical_padding")
        self.assertIn("config.tab.vertical_padding", self.beacon._DOCTOR_ADVICE)

    def test_pane_title_bar_is_set_reset_and_passed_to_the_layout(self):
        self.assertFalse(self.beacon._pane_title_bar())
        self.assertEqual(self.beacon._layout_args()[-4:], ["--pane-title-bar", "off", "--rich-tabs", "off"])
        self._run("pane-title-bar", "on")
        self.assertIs(self._saved()["pane_title_bar"], True)
        self.assertNotIn("tab", self._saved())
        self.assertEqual(self.beacon._layout_args()[-4:], ["--pane-title-bar", "on", "--rich-tabs", "off"])
        self.assertIn("pane-title-bar", self._run().split())
        self._run("pane-title-bar", "reset")
        self.assertNotIn("pane_title_bar", self._saved())
        for bad in (("pane-title-bar", "1"), ("pane-title-bar", "on", "off")):
            with self.subTest(bad=bad), self.assertRaises(SystemExit):
                self._run(*bad)

    def test_a_malformed_pane_title_bar_is_logged_and_reads_as_off(self):
        for raw in ("on", 1, "true"):
            with self.subTest(raw=raw), \
                    mock.patch.object(self.beacon, "_load_config",
                                      return_value={"pane_title_bar": raw}), \
                    mock.patch.object(self.beacon, "log_error") as logged:
                self.assertFalse(self.beacon._pane_title_bar())
                self.assertEqual(logged.call_args.args[0], "config.pane_title_bar")
        self.assertIn("config.pane_title_bar", self.beacon._DOCTOR_ADVICE)

    def test_the_tab_group_lists_and_resets_every_tab_setting(self):
        self._run("tab.style", "regular")
        self._run("tab.font-size", "18")
        self._run("tab.indent.2", "6")
        self._run("tab.vertical-padding", "8")
        listed = self._run("tab").split()
        self.assertEqual(listed, ["tab.rich", "off", "tab.style", "regular", "tab.look", "modern", "tab.indent.1", "3",
                                  "tab.indent.2", "6", "tab.font-size", "18",
                                  "tab.vertical-padding", "8"])
        self._run("tab", "reset")
        self.assertNotIn("tab", self._saved())
        with self.assertRaises(SystemExit):
            self._run("tab", "minimal")

    def test_auto_pause_is_off_until_set(self):
        self.assertIsNone(self.beacon._auto_pause_seconds())
        with mock.patch.object(self.beacon, "_serve_answering", return_value=True):
            self._run("auto-pause", "30m")
        self.assertEqual(self._saved()["auto_pause"], "30m")
        self.assertEqual(self.beacon._auto_pause_seconds(), 1800)
        self._run("auto-pause", "off")
        self.assertNotIn("auto_pause", self._saved())
        self.assertIsNone(self.beacon._auto_pause_seconds())
        with self.assertRaises(SystemExit):
            self._run("auto-pause", "soon")

    def test_setting_auto_pause_says_when_serve_is_not_running(self):
        with mock.patch.object(self.beacon, "_serve_answering", return_value=False):
            out = self._run("auto-pause", "1h")
        self.assertIn("beacon serve install", out)
        with mock.patch.object(self.beacon, "_serve_answering", return_value=True):
            out = self._run("auto-pause", "1h")
        self.assertNotIn("beacon serve install", out)

    def test_a_malformed_auto_pause_is_logged_and_reads_as_off(self):
        self.config.parent.mkdir(parents=True, exist_ok=True)
        self.config.write_text(json.dumps({"auto_pause": "0m"}))
        with mock.patch.object(self.beacon, "log_error") as logged:
            self.assertIsNone(self.beacon._auto_pause_seconds())
        self.assertEqual(logged.call_args.args[0], "config.auto_pause")

    def test_a_malformed_config_is_not_overwritten(self):
        self.config.parent.mkdir(parents=True)
        self.config.write_text("{not json")
        with self.assertRaises(SystemExit):
            self._run("tab.style", "compact")
        self.assertEqual(self.config.read_text(), "{not json")


class PlanModeAwareness(BeaconTest):
    """PERM-01 / PERM-02 — the third axis is observed and published, and paints
    no terminal surface.

    The tab has two channels and colour is the only pre-attentive one, so it
    answers urgency alone; the glyph slot carries the declared mode. Plan mode
    surfaces in the sessions view, which has room for a word."""

    def test_hook_records_the_permission_mode_it_was_handed(self):
        args = mock.Mock(event="PreToolUse")
        payload = {"permission_mode": "plan", "tool_name": "Read"}
        with mock.patch.object(sys, "stdin", io.StringIO(json.dumps(payload))):
            self.beacon.cmd_hook(args)
        self.assertTrue(self.beacon.read_planning())

    def test_leaving_plan_mode_is_observed_on_the_next_hook(self):
        self.beacon.write_state("permission_mode", "plan")
        args = mock.Mock(event="PreToolUse")
        with mock.patch.object(
                sys, "stdin",
                io.StringIO(json.dumps({"permission_mode": "default"}))):
            self.beacon.cmd_hook(args)
        self.assertFalse(self.beacon.read_planning())

    def test_a_payload_without_the_field_leaves_the_recorded_value(self):
        # PERM-01: absent is not "not planning" — a payload that omits the field
        # would otherwise drop the axis on every hook that carries no mode.
        self.beacon.write_state("permission_mode", "plan")
        args = mock.Mock(event="PostToolUse")
        with mock.patch.object(sys, "stdin", io.StringIO(json.dumps({}))):
            self.beacon.cmd_hook(args)
        self.assertTrue(self.beacon.read_planning())

    def test_a_fresh_start_keeps_the_mode_its_own_payload_carries(self):
        # The fresh-start wipe clears the previous tenant's mode; it ran after
        # this hook recorded its own, so a session started in plan mode read as
        # not planning until its next hook.
        args = mock.Mock(event="SessionStart")
        payload = {"permission_mode": "plan", "source": "startup", "cwd": "/work/acme/widget"}
        with mock.patch.object(self.beacon, "_publish_anchor"), \
             mock.patch.object(self.beacon, "_sweep_stale_state"), \
             mock.patch.object(sys, "stdin", io.StringIO(json.dumps(payload))):
            self.beacon.cmd_hook(args)
        self.assertTrue(self.beacon.read_planning())

    def test_a_fresh_start_command_keeps_its_own_prompt_and_mode(self):
        args = mock.Mock(event="UserPromptSubmit")
        prompt = f"/{self.beacon.FRESH_START_COMMANDS[0]} new-feature"
        payload = {"permission_mode": "plan", "prompt": prompt}
        with mock.patch.object(sys, "stdin", io.StringIO(json.dumps(payload))):
            self.beacon.cmd_hook(args)
        self.assertTrue(self.beacon.read_planning())
        self.assertIn(prompt, self.beacon.read_state("latest_turn") or "")

    def test_the_other_permission_modes_are_not_planning(self):
        for mode in ("default", "acceptEdits", "auto"):
            with self.subTest(permission_mode=mode):
                self.beacon.write_state("permission_mode", mode)
                self.assertFalse(self.beacon.read_planning())

    def test_planning_leaves_the_tab_colour_to_the_activity(self):
        # PERM-02: the activity color tells the truth about a planning session — it
        # is working while it researches and blocked on the plan card — so there
        # is nothing for the permission axis to correct.
        for activity, state in (("idle", "idle"), ("working", "working"),
                                ("blocked", "blocked")):
            with self.subTest(activity=activity):
                self.cli_calls.clear()
                self.beacon.apply({
                    **_base_state(), "activity": activity, "planning": True,
                })
                self.assertIn(("tab-color", self.beacon._tab_hex(state)),
                              self.cli_calls)

    def test_planning_leaves_the_tab_glyph_to_the_mode(self):
        self.beacon.apply({
            **_base_state(), "mode": "release", "activity": "blocked",
            "planning": True,
        })
        snap = self.beacon.read_state_json("resolved", {})
        self.assertEqual(snap["title_prefix"], "🚀 ")

    def test_a_planning_dev_session_carries_only_the_lead(self):
        self.beacon.apply({**_base_state(), "planning": True})
        snap = self.beacon.read_state_json("resolved", {})
        self.assertEqual(snap["title_prefix"], self.beacon.DEV_TITLE_LEAD)

    def test_the_activity_axis_survives_plan_mode(self):
        # The observation is recorded and published; nothing about the activity
        # axis changes underneath it.
        self.beacon.write_state("permission_mode", "plan")
        self.beacon.write_state("activity", "blocked")
        state = self.beacon.resolve()
        self.assertTrue(state["planning"])
        self.assertEqual(state["activity"], "blocked")

    def test_a_fresh_start_drops_a_prior_tenants_plan_mode(self):
        self.beacon.write_state("permission_mode", "plan")
        self.beacon._wipe_session_for_fresh_start()
        self.assertFalse(self.beacon.read_planning())

    def test_planning_is_not_reachable_from_a_declared_mode(self):
        # The permission axis has no declared tier at all: it is the user's own
        # Claude Code keystroke, and beacon exposes no way to pin it.
        self.assertNotIn("permission", self.beacon.VALID_FIELDS)
        self.assertNotIn(self.beacon.PLAN_PERMISSION_MODE, self.beacon.MODES)


class TitleLeadIsConstant(BeaconTest):
    """TITLE-06 — every label leads with the same width, so the strip does not
    jitter between inset and flush rows. A mode spends it on its glyph; a dev
    session spends it on a space, which claims nothing."""

    def test_a_dev_session_leads_with_whitespace(self):
        self.beacon.apply({**_base_state()})
        snap = self.beacon.read_state_json("resolved", {})
        self.assertEqual(snap["title_prefix"], self.beacon.DEV_TITLE_LEAD)
        self.assertTrue(snap["title_prefix"].isspace())

    def test_no_mode_declares_the_dev_lead_as_a_glyph(self):
        # A mark on the ~90% of tabs that are dev would cost the rare marks the
        # salience that is their whole job, and would make the default read as a
        # fifth phase rather than the absence of one.
        self.assertNotIn(self.beacon.DEV_MODE, self.beacon.MODE_SPECS)
        self.assertTrue(self.beacon.DEV_TITLE_LEAD.isspace())

    def test_every_mode_leads_with_its_glyph(self):
        for mode, spec in self.beacon.MODE_SPECS.items():
            with self.subTest(mode=mode):
                lead = self.beacon._mode_glyph_for({"mode": mode})
                self.assertTrue(lead.startswith(spec["glyph"]))
                self.assertFalse(lead.isspace())


class AxesAreIndependent(BeaconTest):
    """The point of the split: a declared mode and observed activity coexist.

    Under the merged field these states were unreachable — `resolve()` walked a
    provider chain with the override above the hook signal, so a mode always won
    and the activity was discarded. A session in `release`, `retro`, or `done`
    therefore could not report that it was blocked on the user, which is the one
    signal meant to interrupt."""

    def test_release_and_waiting_coexist(self):
        self.beacon.write_mode("release", "cutting v2.5")
        self.beacon.write_state("activity", "blocked")
        state = self.beacon.resolve()
        self.assertEqual(state["mode"], "release")
        self.assertEqual(state["activity"], "blocked")
        self.assertEqual(state["note"], "cutting v2.5")

    def test_interrupt_reaches_the_tab_through_a_mode(self):
        # The tab color is the interrupt channel, so it has to report `blocked`
        # even while the pane sits in a mode profile.
        self.beacon.apply({
            **_base_state(), "mode": "release", "activity": "blocked",
        })
        self.assertIn(("tab-color", self.beacon._tab_hex("blocked")), self.cli_calls,
                      "a moded session blocked on the user must still read as blocked")
        self.assertIn(("uservar", "beacon_title_prefix", "🚀 "), self.cli_calls,
                      "and its glyph, so the tab says both things at once")

    def test_activity_never_displaces_the_mode_surfaces(self):
        # Whatever the activity, the pane stays in the beacon profile and the tab
        # keeps its glyph — only the color moves. Asserted on the snapshot rather
        # than the emitted calls, because a profile is only *swapped* when it
        # changes (RENDER-07), so the second pass through here emits nothing.
        for activity, hex_color in (("idle", "idle"), ("working", "working"),
                                    ("blocked", "blocked")):
            with self.subTest(activity=activity):
                self.beacon.apply({
                    **_base_state(), "mode": "pause", "activity": activity,
                })
                snap = self.beacon.read_state_json("resolved", {})
                self.assertEqual(snap["profile"], "beacon")
                self.assertEqual(snap["title_prefix"], "⏸ ")
                self.assertEqual(snap["color_state"], hex_color)

    def test_activity_survives_entering_a_mode(self):
        # The merged field overwrote it; separate files cannot.
        self.beacon.write_state("activity", "blocked")
        self.beacon.write_mode("release", "")
        self.assertEqual(self.beacon.read_activity(), "blocked",
                         "entering a mode must not discard what the hooks observed")

    def test_hook_activity_writes_through_a_mode(self):
        # The Stop hook reports a calm turn regardless of mode; the mode stays.
        self.beacon.write_mode("retro", "writing it up")
        args = mock.Mock(event="Stop")
        with mock.patch.object(sys, "stdin", io.StringIO("{}")):
            self.beacon.cmd_hook(args)
        self.assertEqual(self.beacon.read_activity(), "idle")
        self.assertEqual(self.beacon.read_mode(), ("retro", "writing it up"))


class ModeIsATuple(BeaconTest):
    """A mode and its note are one value with one writer, so they live in one
    file: only entering a mode sets either, and leaving one drops both."""

    def test_leaving_a_mode_drops_its_note(self):
        self.beacon.write_mode("pause", "waiting for VPN")
        self.beacon.write_mode(self.beacon.DEV_MODE)
        self.assertEqual(self.beacon.read_mode(), ("dev", ""))

    def test_dev_mode_stores_no_file(self):
        # "No mode" has exactly one representation on disk — an absent file —
        # rather than a sentinel a reader has to know about.
        self.beacon.write_mode("done", "finished")
        self.assertIsNotNone(self.beacon.read_state("mode"))
        self.beacon.write_mode(self.beacon.DEV_MODE)
        self.assertIsNone(self.beacon.read_state("mode"))

    def test_unknown_mode_name_reads_as_dev(self):
        # Live state still holds `wrapping`, retired in the pre-SDLC rename.
        self.beacon.write_state("mode", json.dumps({"name": "wrapping", "note": "x"}))
        self.assertEqual(self.beacon.read_mode(), ("dev", ""))

    def test_corrupt_mode_file_reads_as_dev(self):
        for raw in ("{not json", '"a string"', "[]", "null"):
            with self.subTest(raw=raw):
                self.beacon.write_state("mode", raw)
                self.assertEqual(self.beacon.read_mode(), ("dev", ""))


class ActivityHasNoOverrideTier(BeaconTest):
    """`beacon status` sets modes only. An activity pinned above the hooks goes
    stale the moment the session moves on, and every instance found in live state
    was contradicting the hooks it outranked — tabs painted `working` for months
    while the session was in fact blocked on the user."""

    def test_status_rejects_an_activity_value(self):
        parser = self.beacon._build_parser()
        with mock.patch.object(sys, "stderr", io.StringIO()):
            with self.assertRaises(SystemExit):
                parser.parse_args(["status", "working"])

    def test_status_accepts_every_mode_and_dev(self):
        parser = self.beacon._build_parser()
        for name in (self.beacon.DEV_MODE, *self.beacon.MODES):
            with self.subTest(name=name):
                self.assertEqual(parser.parse_args(["status", name]).mode, name)

    def test_status_dev_leaves_the_mode(self):
        self.beacon.write_mode("release", "v2.5")
        self.beacon.cmd_status(mock.Mock(mode=self.beacon.DEV_MODE, note=[]))
        self.assertEqual(self.beacon.read_mode(), ("dev", ""))

    def test_set_takes_no_state_field(self):
        self.assertEqual(self.beacon.VALID_FIELDS, ("project", "task"),
                         "overrides remain only where a provider chain sits below them")


class ReleaseMode(BeaconTest):
    """STATE-10: release is the active "ship-it flow in progress" mode, set via
    `release`. Like retro it freezes no identity, persists across a prompt, and
    carries no badge glyph; it keeps the user's pane, marked by the status
    panel's ribbon."""

    def test_release_keeps_the_pane_and_marks_the_tab(self):
        self.beacon.apply({**_base_state(), "activity": "idle"})
        self.cli_calls.clear()

        self.beacon.apply({**_base_state(), "mode": "release"})

        self.assertEqual([c for c in self.cli_calls if c[0] == "set-profile"], [],
                         "release keeps the user's pane")
        self.assertIn(("uservar", "beacon_title_prefix", "🚀 "), self.cli_calls,
                      "the mode's only cross-tab surface is its glyph")
        self.assertIn(("tab-color", self.beacon._tab_hex("idle")), self.cli_calls,
                      "the tab color reports activity, so an idle release stays calm")

    def test_release_badge_has_no_glyph(self):
        self.beacon.apply({**_base_state(), "mode": "release"})
        self.assertEqual(
            _uservar_emits(self.cli_calls, "beacon_project"),
            [("uservar", "beacon_project", "acme/widget")],
            "release carries its cue in the status panel's ribbon, not a badge glyph",
        )

    def test_release_command_sets_status_without_freezing_identity(self):
        # Like retro (and unlike pause/STATE-03), release does not snapshot overrides.
        self.beacon.write_state("resolved", json.dumps({
            "project": "shown-proj", "project_provider": "git-remote",
            "task": "shown-task", "task_provider": "pr",
        }))
        self.beacon.cmd_release(mock.Mock(note=["v2", "ship"]))
        self.assertEqual(self.beacon.read_mode()[0], "release")
        self.assertEqual(self.beacon.read_mode()[1], "v2 ship")
        self.assertIsNone(self.beacon.read_state("override.project"),
                          "entering a mode must not pin the identity")
        self.assertIsNone(self.beacon.read_state("override.task"))

    def test_release_persists_across_prompt(self):
        # STATE-04 auto-resume is paused-only; a returning prompt must not clear
        # release (a shipping session stays in flight until explicitly resumed).
        self.beacon.write_mode("release")
        args = mock.Mock(event="UserPromptSubmit")
        with mock.patch.object(sys, "stdin", io.StringIO(json.dumps({"prompt": "one more thing"}))):
            self.beacon.cmd_hook(args)
        self.assertEqual(self.beacon.read_mode()[0], "release",
                         "release is a deliberate mode — it persists until cleared")


class DataDirResolution(BeaconTest):
    """§6.2: every caller keeps state in one directory, computed from the
    environment the same way whatever loaded the plugin, so two installs side by
    side (a marketplace copy and an inline one) never split the sessions between
    two trees. State an earlier install left in Claude Code's per-install dirs
    is adopted into it once."""

    def setUp(self):
        super().setUp()
        self._home = tempfile.TemporaryDirectory()
        self.addCleanup(self._home.cleanup)
        home = mock.patch("pathlib.Path.home", return_value=Path(self._home.name))
        home.start()
        self.addCleanup(home.stop)
        self.legacy = Path(self._home.name) / ".claude" / "plugins" / "data"
        self.beacon.LEGACY_DATA_ROOT = self.legacy

    def _resolve(self, **env):
        keep = {k: v for k, v in os.environ.items()
                if k not in ("BEACON_DATA_DIR", "XDG_STATE_HOME", "CLAUDE_PLUGIN_DATA")}
        with mock.patch.dict(os.environ, {**keep, **env}, clear=True):
            return self.beacon._data_dir()

    def test_every_caller_lands_on_the_xdg_state_dir(self):
        home = Path(self._home.name)
        self.assertEqual(self._resolve(), home / ".local" / "state" / "beacon")
        self.assertEqual(self._resolve(XDG_STATE_HOME="/x/state"), Path("/x/state/beacon"))

    def test_the_per_install_dir_claude_code_hands_a_hook_is_not_used(self):
        # The split this closes: a marketplace and an inline install each get
        # their own CLAUDE_PLUGIN_DATA.
        home = Path(self._home.name)
        for handed in ("beacon-inline", "beacon-chris-peterson"):
            with self.subTest(handed=handed):
                self.assertEqual(self._resolve(CLAUDE_PLUGIN_DATA=str(self.legacy / handed)),
                                 home / ".local" / "state" / "beacon")

    def test_beacon_data_dir_names_it_outright(self):
        self.assertEqual(self._resolve(BEACON_DATA_DIR="/scratch/b"), Path("/scratch/b"))

    def _legacy_file(self, install, rel, text, mtime):
        f = self.legacy / install / rel
        f.parent.mkdir(parents=True, exist_ok=True)
        f.write_text(text)
        os.utime(f, (mtime, mtime))
        return f

    def _adopt(self):
        (self.beacon.DATA_DIR / "adopted").unlink(missing_ok=True)
        self.beacon._adopt_legacy_state()

    def test_only_beacons_own_install_dirs_are_adopted(self):
        for name in ("beacon-inline", "beacon-chris-peterson", "beacon-panel-spike-inline", "anchor-inline"):
            (self.legacy / name).mkdir(parents=True)
        self.assertEqual([d.name for d in self.beacon._legacy_data_dirs()],
                         ["beacon-chris-peterson", "beacon-inline"])

    def test_adoption_merges_both_installs_with_the_newer_copy_winning(self):
        self._legacy_file("beacon-inline", "state/aaaa.activity", "idle", 1000)
        self._legacy_file("beacon-chris-peterson", "state/bbbb.activity", "working", 1000)
        self._legacy_file("beacon-inline", "state/cccc.task", "older", 1000)
        self._legacy_file("beacon-chris-peterson", "state/cccc.task", "newer", 2000)
        self._legacy_file("beacon-inline", "cache/engaged-GUID", "", 1000)
        self._adopt()
        state = self.beacon.STATE_DIR
        self.assertEqual((state / "aaaa.activity").read_text(), "idle")
        self.assertEqual((state / "bbbb.activity").read_text(), "working")
        self.assertEqual((state / "cccc.task").read_text(), "newer")
        self.assertEqual((state / "cccc.task").stat().st_mtime, 2000,
                         "the copy keeps its mtime, which the activity window reads")
        self.assertTrue((self.beacon.CACHE_DIR / "engaged-GUID").exists())
        if os.name == "posix":
            self.assertEqual((state / "aaaa.activity").stat().st_mode & 0o777, 0o600)

    def test_adoption_runs_once_and_never_overwrites_newer_state(self):
        self._legacy_file("beacon-inline", "state/aaaa.task", "from 2.x", 1000)
        self._adopt()
        self.beacon.write_state("task", "since 3.0")
        (self.beacon.STATE_DIR / "aaaa.task").write_text("since 3.0")
        self.beacon._adopt_legacy_state()
        self.assertEqual((self.beacon.STATE_DIR / "aaaa.task").read_text(), "since 3.0")

    def test_serve_carries_a_2x_sessions_later_writes_forward(self):
        self._adopt()
        late = (self.beacon.DATA_DIR / "adopted").stat().st_mtime + 60
        self._legacy_file("beacon-inline", "state/eeee.activity", "working", late)
        self.beacon._adopt_legacy_state()
        self.assertFalse((self.beacon.STATE_DIR / "eeee.activity").exists(),
                         "an ordinary invocation stops at the marker")
        self.beacon._adopt_legacy_state(again=True)
        self.assertEqual((self.beacon.STATE_DIR / "eeee.activity").read_text(), "working")

    def test_serve_never_brings_back_what_3x_deleted(self):
        self._legacy_file("beacon-inline", "state/ffff.mode", "pause", 1000)
        self._legacy_file("beacon-inline", "logs/errors.log", "2.x\n", 1000)
        self._adopt()
        (self.beacon.STATE_DIR / "ffff.mode").unlink()
        late = (self.beacon.DATA_DIR / "adopted").stat().st_mtime + 60
        self._legacy_file("beacon-inline", "logs/errors.log", "2.x later\n", late)
        self.beacon._adopt_legacy_state(again=True)
        self.assertFalse((self.beacon.STATE_DIR / "ffff.mode").exists(),
                         "a resumed mode stays resumed")
        self.assertEqual((self.beacon.LOGS_DIR / "errors.log").read_text(), "2.x\n",
                         "the repeat pass leaves 3.0's log alone")

    def test_adoption_retires_the_2x_pointer(self):
        pointer = Path(os.environ["XDG_CONFIG_HOME"]) / "beacon" / "data-dir"
        pointer.parent.mkdir(parents=True, exist_ok=True)
        pointer.write_text(str(self.legacy / "beacon-inline"))
        self._adopt()
        self.assertFalse(pointer.exists())

    def test_doctor_names_an_install_still_writing_the_old_dir(self):
        self._adopt()
        self._legacy_file("beacon-chris-peterson", "state/dddd.activity", "idle",
                          (self.beacon.DATA_DIR / "adopted").stat().st_mtime + 60)
        with mock.patch.object(self.beacon, "_is_iterm_installed", return_value=False):
            checks = self.beacon._doctor_checks()
        older = [c for c in checks if c["name"] == "older install"]
        self.assertEqual(len(older), 1)
        self.assertIn("beacon-chris-peterson", older[0]["detail"])


class ModeProfileDerivation(unittest.TestCase):
    """RENDER-07 / §6.6: install writes the one beacon profile and sweeps the
    ones an earlier install left; no mode has a profile of its own (RENDER-05,
    retired). THEME-01: hexes are single-sourced in MODE_SPECS."""

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.beacon = _load_beacon(Path(self._tmp.name))
        _no_iterm_prefs(self, self.beacon)
        self.addCleanup(self._tmp.cleanup)
        self._home = tempfile.TemporaryDirectory()
        self.addCleanup(self._home.cleanup)
        home_patcher = mock.patch("pathlib.Path.home", return_value=Path(self._home.name))
        home_patcher.start()
        self.addCleanup(home_patcher.stop)

    def test_hex_to_color_components(self):
        comps = self.beacon._hex_to_color_components("44475a")
        self.assertAlmostEqual(comps["Red Component"], 0x44 / 255.0)
        self.assertAlmostEqual(comps["Green Component"], 0x47 / 255.0)
        self.assertAlmostEqual(comps["Blue Component"], 0x5a / 255.0)
        self.assertEqual(comps["Color Space"], "sRGB")
        self.assertEqual(comps["Alpha Component"], 1.0)

    def test_install_writes_the_one_beacon_profile(self):
        profiles_dir = (Path(self._home.name) / "Library" / "Application Support"
                        / "iTerm2" / "DynamicProfiles")
        profiles_dir.mkdir(parents=True)
        # What an earlier install left: the 2.x base and its mode profiles.
        for stale in ("beacon-dev", "beacon-pause", "beacon-release", "beacon-done"):
            (profiles_dir / f"{stale}.json").write_text(
                json.dumps({"Profiles": [{"Name": stale, "Guid": stale}]}))
        ok, msg = self.beacon.install_dynamic_profile()
        self.assertTrue(ok, msg)
        self.assertEqual(sorted(p.name for p in profiles_dir.glob("beacon*.json")),
                         ["beacon.json"])
        self.assertIn("removed retired beacon-dev.json, beacon-done.json, "
                      "beacon-pause.json, beacon-release.json", msg)
        base = json.loads((profiles_dir / "beacon.json").read_text())["Profiles"][0]
        self.assertEqual(base["Name"], "beacon")
        self.assertNotIn("Background Color", base, "base inherits its background")
        self.assertNotIn("Use Separate Colors for Light and Dark Mode", base,
                         "the light/dark switch is the parent profile's to set — "
                         "forcing it off points a stock profile at its white "
                         "light-mode background")
        # Whichever set that switch selects, the ready-gray default has to be there.
        ready = self.beacon.COLOR_PALETTE["idle"]
        for key in ("Badge Color", "Badge Color (Light)", "Badge Color (Dark)"):
            self.assertAlmostEqual(base[key]["Red Component"],
                                   int(ready[0:2], 16) / 255.0, msg=key)

    def test_a_split_pane_starts_where_the_pane_it_split_from_is(self):
        ok, msg = self.beacon.install_dynamic_profile()
        self.assertTrue(ok, msg)
        profiles_dir = (Path(self._home.name) / "Library" / "Application Support"
                        / "iTerm2" / "DynamicProfiles")
        base = json.loads((profiles_dir / "beacon.json").read_text())["Profiles"][0]
        self.assertEqual(base["AWDS Pane Option"], "Recycle")
        # iTerm2 ignores the option unless its paired directory key is present,
        # even though Recycle never reads the value.
        self.assertIn("AWDS Pane Directory", base)
        # iTerm2 reads a per-scope rule only in Advanced mode.
        self.assertEqual(base["Custom Directory"], "Advanced")
        # The two scopes beacon does not claim stay the parent's to answer.
        for unclaimed in ("AWDS Tab Option", "AWDS Window Option", "Working Directory"):
            self.assertNotIn(unclaimed, base)

    def test_dev_is_never_a_mode(self):
        # `dev` is the absence of a mode — the empty mode file — so it must not
        # appear in the table that drives glyphs, profiles, and the CLI choices.
        self.assertNotIn(self.beacon.DEV_MODE, self.beacon.MODE_SPECS)
        self.assertEqual(set(self.beacon.MODES), set(self.beacon.MODE_SPECS))

    def test_activity_tables_agree(self):
        self.assertEqual(set(self.beacon.ACTIVITIES),
                         set(self.beacon.ACTIVITY_TO_COLOR_STATE))
        self.assertLessEqual(set(self.beacon.ACTIVITY_TO_COLOR_STATE.values()),
                             set(self.beacon.COLOR_PALETTE),
                             "every color state an activity maps to needs a hex")
        self.assertIn(self.beacon.DEFAULT_ACTIVITY, self.beacon.ACTIVITIES)
        # Every color state is an activity's. Nothing else reaches the channel
        # (PERM-02): color is the only pre-attentive one, so it answers urgency
        # and nothing else.
        self.assertEqual(set(self.beacon.ACTIVITY_TO_COLOR_STATE.values()),
                         set(self.beacon.COLOR_PALETTE))

    def test_no_mode_paints_the_pane(self):
        # RENDER-05: a mode's cue is the status panel's ribbon, which any
        # terminal draws, so no mode names a profile, background, or watermark.
        for mode, spec in self.beacon.MODE_SPECS.items():
            for key in ("profile", "guid", "background", "image", "blend"):
                self.assertNotIn(key, spec, f"{mode} names a pane {key}")

    def test_every_mode_carries_a_label(self):
        # The ribbon and Claude Code's footer of modes show it (STATUS-09).
        for mode, spec in self.beacon.MODE_SPECS.items():
            self.assertTrue(spec["label"], f"{mode} should carry a label")

    def test_every_mode_carries_a_glyph(self):
        # The glyph is the mode's *only* cross-tab surface, so a mode without one
        # is invisible from any tab the user isn't looking at.
        for mode, spec in self.beacon.MODE_SPECS.items():
            self.assertTrue(spec["glyph"], f"{mode} should carry a tab glyph")

class ItermNotificationsFollowTheUser(unittest.TestCase):
    """RENDER-06 / CMD-32: the beacon profiles leave iTerm2's own alerts to the
    parent profile until `config iterm-notifications` turns them on or off."""

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.beacon = _load_beacon(Path(self._tmp.name))
        self._home = tempfile.TemporaryDirectory()
        self.addCleanup(self._home.cleanup)
        home_patcher = mock.patch("pathlib.Path.home", return_value=Path(self._home.name))
        home_patcher.start()
        self.addCleanup(home_patcher.stop)
        cfg_dir = Path(self._tmp.name) / "cfg"
        (cfg_dir / "beacon").mkdir(parents=True, exist_ok=True)
        self.config = cfg_dir / "beacon" / "config.json"
        xdg = mock.patch.dict(os.environ, {"XDG_CONFIG_HOME": str(cfg_dir)})
        xdg.start()
        self.addCleanup(xdg.stop)
        iterm = mock.patch.object(self.beacon, "_is_iterm_installed", return_value=True)
        iterm.start()
        self.addCleanup(iterm.stop)

    def _profiles(self):
        d = (Path(self._home.name) / "Library" / "Application Support"
             / "iTerm2" / "DynamicProfiles")
        names = [self.beacon.BASE_PROFILE_NAME]
        return [json.loads((d / f"{n}.json").read_text())["Profiles"][0] for n in names]

    def _config(self, *values):
        with mock.patch("sys.stdout", new_callable=io.StringIO) as out:
            self.beacon.cmd_config(mock.Mock(setting="iterm-notifications", values=list(values)))
        return out.getvalue()

    def test_by_default_the_parent_profile_decides(self):
        ok, msg = self.beacon.install_dynamic_profile()
        self.assertTrue(ok, msg)
        for prof in self._profiles():
            for key in self.beacon.ITERM_ALERT_KEYS:
                self.assertNotIn(key, prof, f"{prof['Name']} must inherit {key}")
        self.assertEqual(self._config().strip(), "profile")

    def test_off_turns_both_alerts_off_in_every_profile_at_once(self):
        self._config("off")
        self.assertEqual(json.loads(self.config.read_text()), {"iterm_notifications": False})
        for prof in self._profiles():
            for key in self.beacon.ITERM_ALERT_KEYS:
                self.assertIs(prof[key], False, f"{prof['Name']}: {key}")

    def test_reset_hands_them_back_to_the_parent(self):
        self._config("off")
        self._config("reset")
        self.assertEqual(json.loads(self.config.read_text()), {})
        for prof in self._profiles():
            for key in self.beacon.ITERM_ALERT_KEYS:
                self.assertNotIn(key, prof)

    def test_a_malformed_value_reads_as_the_parents(self):
        self.config.write_text(json.dumps({"iterm_notifications": "nope"}))
        self.assertIsNone(self.beacon._iterm_notifications())


class CustomizableButtons(unittest.TestCase):
    """STATUS-06: the status panel's web and code buttons take their
    command from `buttons.<name>.cmd`, read on the press."""

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.beacon = _load_beacon(Path(self._tmp.name))
        self._home = tempfile.TemporaryDirectory()
        self.addCleanup(self._home.cleanup)
        home_patcher = mock.patch("pathlib.Path.home", return_value=Path(self._home.name))
        home_patcher.start()
        self.addCleanup(home_patcher.stop)
        self._cfg_dir = Path(self._tmp.name) / "cfg"
        (self._cfg_dir / "beacon").mkdir(parents=True, exist_ok=True)

    def _config(self, **keys):
        (self._cfg_dir / "beacon" / "config.json").write_text(json.dumps(keys))
        return mock.patch.dict(os.environ, {"XDG_CONFIG_HOME": str(self._cfg_dir)})

    def _buttons(self, **by_name):
        return self._config(buttons=by_name)

    def _profiles_dir(self):
        return (Path(self._home.name) / "Library" / "Application Support"
                / "iTerm2" / "DynamicProfiles")

    def test_defaults_when_no_config_is_present(self):
        with self._config():
            self.assertEqual(self.beacon._button_cmd("web"), "")
            self.assertEqual(self.beacon._button_cmd("code"), "code")

    def test_the_cmd_is_read_from_the_block(self):
        with self._buttons(web={"cmd": "git web"}):
            self.assertEqual(self.beacon._button_cmd("web"), "git web")

    def test_a_blank_value_falls_back_rather_than_disabling(self):
        # A blank code cmd has nothing to launch, so it means "the default".
        with self._buttons(code={"cmd": "   "}):
            self.assertEqual(self.beacon._button_cmd("code"), "code")

    def test_a_non_dict_block_is_ignored(self):
        # A hand-edited config can put a string where the block goes; defaults
        # are the answer, not a crash on a click.
        with self._config(buttons={"web": "git web"}):
            self.assertEqual(self.beacon._button_cmd("web"), "")
        with self._config(buttons="web"):
            self.assertEqual(self.beacon._button_cmd("web"), "")

    def test_a_2x_statusbar_block_still_sets_the_buttons(self):
        # 3.0 moved the block from `statusbar.buttons` and read nothing at the
        # old path, so a 2.x editor command silently reverted to `code`.
        with self._config(statusbar={"buttons": {"code": {"label": "↗ jetbrains", "cmd": "jb"},
                                                 "web": {"label": "↖ web", "cmd": ""}}}):
            self.assertEqual(self.beacon._button_cmd("code"), "jb")
            self.assertEqual(self.beacon._button_cmd("web"), "")
            self.assertEqual(self.beacon._button_label("code"), "↗ jetbrains")
            self.assertEqual(self.beacon._button_label("web"), "↖ web")

    def test_the_buttons_block_wins_over_the_2x_block_field_by_field(self):
        with self._config(buttons={"code": {"cmd": "subl -n"}},
                          statusbar={"buttons": {"code": {"label": "↗ jetbrains", "cmd": "jb"}}}):
            self.assertEqual(self.beacon._button_cmd("code"), "subl -n")
            self.assertEqual(self.beacon._button_label("code"), "↗ jetbrains")

    def test_the_label_is_read_from_the_block(self):
        with self._buttons(code={"cmd": "jb", "label": " ↗ jetbrains "}, web={"label": "repo"}):
            self.assertEqual(self.beacon._button_label("code"), "↗ jetbrains")
            self.assertEqual(self.beacon._button_label("web"), "repo")

    def test_an_unset_label_says_what_the_button_runs(self):
        with self._buttons(code={"cmd": "/usr/local/bin/subl -n"}):
            self.assertEqual(self.beacon._button_label("code"), "subl .")
            self.assertEqual(self.beacon._button_label("web"), "web →")

    def test_the_panel_head_carries_both_labels(self):
        with self._buttons(code={"cmd": "jb", "label": "↗ jetbrains"}):
            head = self.beacon._status_panel_head()
        self.assertEqual(head["code_label"], "↗ jetbrains")
        self.assertEqual(head["code_editor"], "jb")
        self.assertEqual(head["web_label"], "web →")

    def test_no_placeholder_survives_into_the_written_profile(self):
        # An unsubstituted placeholder still parses as JSON, so it ships as a
        # literal `__BEACON_…__` button title rather than failing the install.
        with self._config():
            ok, msg = self.beacon.install_dynamic_profile()
        self.assertTrue(ok, msg)
        for path in self._profiles_dir().glob("beacon-*.json"):
            with self.subTest(profile=path.name):
                self.assertNotIn("__BEACON_", path.read_text())

    def test_a_cmd_is_argv_not_a_shell_line(self):
        # No shell=True anywhere on the click path: a config value must reach
        # the program as literal argv, so metacharacters can't be evaluated.
        calls = []

        def fake_run(argv, **kw):
            calls.append((argv, kw.get("shell")))
            return types.SimpleNamespace(returncode=0, stderr=b"", stdout="")

        with self._buttons(code={"cmd": "ed '$(touch /tmp/pwned)' >out"}), \
             mock.patch.object(self.beacon, "_resolve_editor", return_value="/bin/ed"), \
             mock.patch.object(self.beacon.subprocess, "run", fake_run):
            self.beacon.cmd_open_code(self.beacon.argparse.Namespace(dir="/work/repo"))
        argv, shell = calls[0]
        self.assertIsNot(shell, True)
        self.assertEqual(argv, ["/bin/ed", "$(touch /tmp/pwned)", ">out", "/work/repo"])

    def test_the_code_directory_is_appended_last(self):
        calls = []
        with mock.patch.object(self.beacon, "_resolve_editor", return_value="/bin/code"), \
             mock.patch.object(self.beacon.subprocess, "run",
                               side_effect=lambda a, **k: calls.append(a) or types.SimpleNamespace(
                                   returncode=0, stderr=b"")):
            with self._config():
                self.beacon.cmd_open_code(self.beacon.argparse.Namespace(dir="/work/repo"))
        self.assertEqual(calls[0][-1], "/work/repo")

    def test_the_web_cmd_gets_the_directory_as_its_cwd_not_an_argument(self):
        calls = []
        with self._buttons(web={"cmd": "git web"}), \
             mock.patch.object(self.beacon, "_resolve_editor", return_value="/usr/bin/git"), \
             mock.patch.object(self.beacon.subprocess, "run",
                               side_effect=lambda a, **k: calls.append((a, k.get("cwd"))) or types.SimpleNamespace(
                                   returncode=0, stderr="", stdout="")):
            self.beacon.cmd_open_url(self.beacon.argparse.Namespace(dir="/work/repo"))
        argv, cwd = calls[0]
        self.assertEqual(argv, ["/usr/bin/git", "web"])
        self.assertEqual(cwd, str(Path("/work/repo")))

    def _launch(self, cmd, cwd="/work/repo", branch="topic", project="widgets"):
        """Run the code button with `cmd` configured, returning the argv it
        launched. Token *values* are stubbed so the captured subprocess call is
        the editor's and not a git probe's; `_cmd_token_values` has its own test."""
        calls = []
        with self._buttons(code={"cmd": cmd}), \
             mock.patch.object(self.beacon, "_cmd_token_values",
                               return_value={"dir": cwd, "project": project, "branch": branch}), \
             mock.patch.object(self.beacon, "_resolve_editor", return_value="/bin/ed"), \
             mock.patch.object(self.beacon.subprocess, "run",
                               side_effect=lambda a, **k: calls.append(a) or types.SimpleNamespace(
                                   returncode=0, stderr=b"")):
            self.beacon.cmd_open_code(self.beacon.argparse.Namespace(dir=cwd))
        return calls[0]

    def test_token_values_come_from_the_clicked_directory(self):
        with mock.patch.object(self.beacon, "_project_name_at", return_value="widgets"), \
             mock.patch.object(self.beacon, "p_branch", return_value="topic"):
            self.assertEqual(self.beacon._cmd_token_values(Path("/work/repo")),
                             {"dir": str(Path("/work/repo")), "project": "widgets", "branch": "topic"})

    def test_token_values_are_empty_strings_when_unresolvable(self):
        with mock.patch.object(self.beacon, "_project_name_at", return_value=""), \
             mock.patch.object(self.beacon, "p_branch", return_value=None):
            values = self.beacon._cmd_token_values(Path("/tmp"))
        self.assertEqual(values["project"], "")
        self.assertEqual(values["branch"], "")

    def test_dir_token_positions_the_path_and_suppresses_the_append(self):
        argv = self._launch("ed --goto {dir}/README.md")
        self.assertEqual(argv, ["/bin/ed", "--goto", "/work/repo/README.md"])

    def test_a_token_free_cmd_still_gets_the_append(self):
        self.assertEqual(self._launch("ed -n"), ["/bin/ed", "-n", "/work/repo"])

    def test_a_non_dir_token_does_not_suppress_the_append(self):
        # `{branch}` says nothing about where the path goes, so the directory
        # still needs appending — otherwise the editor opens nothing.
        argv = self._launch("ed --branch {branch}")
        self.assertEqual(argv, ["/bin/ed", "--branch", "topic", "/work/repo"])

    def test_a_value_with_spaces_stays_one_argument(self):
        # The reason substitution is per-argument rather than on the command
        # string: re-splitting would turn one path into two arguments.
        argv = self._launch("ed {dir}", cwd="/work/My Repo")
        self.assertEqual(argv, ["/bin/ed", "/work/My Repo"])

    def test_an_argument_that_expands_to_nothing_is_dropped(self):
        self.assertEqual(self._launch("ed {branch}", branch=""), ["/bin/ed", "/work/repo"])

    def test_doubled_braces_are_literal_and_bare_braces_pass_through(self):
        argv = self._launch("ed {{literal}} {} {dir}")
        self.assertEqual(argv, ["/bin/ed", "{literal}", "{}", "/work/repo"])

    def test_an_unknown_placeholder_names_the_known_ones(self):
        with self._buttons(code={"cmd": "ed {nope}"}), \
             mock.patch.object(self.beacon, "_cmd_token_values",
                               return_value={"dir": "/work/repo", "project": "widgets", "branch": "topic"}), \
             mock.patch.object(self.beacon, "_resolve_editor", return_value="/bin/ed"):
            with self.assertRaises(SystemExit) as cm:
                self.beacon.cmd_open_code(self.beacon.argparse.Namespace(dir="/work/repo"))
        msg = str(cm.exception)
        self.assertIn("{nope}", msg)
        self.assertIn("{dir}", msg)

    def test_a_substituted_value_cannot_introduce_an_argument(self):
        # A directory whose name looks like a flag must arrive as one argv
        # entry, not be re-split into a flag the user never wrote.
        argv = self._launch("ed {dir}", cwd="/work/--rm -rf")
        self.assertEqual(argv, ["/bin/ed", "/work/--rm -rf"])

    def test_tokens_expand_for_the_web_button_too(self):
        calls = []
        with self._buttons(web={"cmd": "gh browse --repo {project}"}), \
             mock.patch.object(self.beacon, "_cmd_token_values",
                               return_value={"dir": "/work/repo", "project": "widgets", "branch": "topic"}), \
             mock.patch.object(self.beacon, "_resolve_editor", return_value="/usr/bin/gh"), \
             mock.patch.object(self.beacon.subprocess, "run",
                               side_effect=lambda a, **k: calls.append((a, k.get("cwd"))) or types.SimpleNamespace(
                                   returncode=0, stderr="", stdout="")):
            self.beacon.cmd_open_url(self.beacon.argparse.Namespace(dir="/work/repo"))
        argv, cwd = calls[0]
        self.assertEqual(argv, ["/usr/bin/gh", "browse", "--repo", "widgets"])
        # The cwd handoff is unconditional for web — there is no append to suppress.
        self.assertEqual(cwd, str(Path("/work/repo")))

    def test_no_git_work_when_the_cmd_has_no_placeholder(self):
        # Resolving the token values costs two git probes; a cmd referencing
        # none of them must not pay for them on every click.
        calls = []
        with self._buttons(code={"cmd": "ed -n"}), \
             mock.patch.object(self.beacon, "_cmd_token_values",
                               side_effect=AssertionError("must not resolve token values")), \
             mock.patch.object(self.beacon, "_resolve_editor", return_value="/bin/ed"), \
             mock.patch.object(self.beacon.subprocess, "run",
                               side_effect=lambda a, **k: calls.append(a) or types.SimpleNamespace(
                                   returncode=0, stderr=b"")):
            self.beacon.cmd_open_code(self.beacon.argparse.Namespace(dir="/work/repo"))
        self.assertEqual(calls[0], ["/bin/ed", "-n", "/work/repo"])

    def test_refresh_requires_iterm(self):
        with mock.patch.object(self.beacon, "_is_iterm_installed", return_value=False):
            with self.assertRaises(SystemExit) as cm:
                self.beacon.cmd_refresh_iterm_profiles(self.beacon.argparse.Namespace())
        self.assertIn("iTerm2", str(cm.exception))

    def test_refresh_rerenders_without_the_rest_of_the_bootstrap(self):
        calls = []
        with mock.patch.object(self.beacon, "_is_iterm_installed", return_value=True), \
             mock.patch.object(self.beacon, "_iterm_prefs", return_value=None), \
             mock.patch.object(self.beacon, "install_dynamic_profile",
                               side_effect=lambda: (calls.append("profile") or (True, "wrote it"))), \
             mock.patch.object(self.beacon, "_install_cli_wrapper",
                               side_effect=AssertionError("must not run the wrapper step")), \
             mock.patch.object(self.beacon, "_install_shell_source",
                               side_effect=AssertionError("must not run the shell step")):
            with contextlib.redirect_stdout(io.StringIO()):
                self.beacon.cmd_refresh_iterm_profiles(
                    self.beacon.argparse.Namespace(remigrate=False))
        self.assertEqual(calls, ["profile"])

    def _refresh(self, shadowed, remigrate=False):
        """Run `beacon refresh-iterm-profiles` over a render that succeeded,
        returning (exit code, everything printed). Any handoff to the CLI lands
        in `self.cli_calls`."""
        out = io.StringIO()
        self.cli_calls = []
        with mock.patch.object(self.beacon, "_is_iterm_installed", return_value=True), \
             mock.patch.object(self.beacon, "install_dynamic_profile",
                               return_value=(True, "wrote it")), \
             mock.patch.object(self.beacon, "_shadowed_profiles", return_value=shadowed), \
             mock.patch("subprocess.run",
                        side_effect=lambda cmd, *a, **k: self.cli_calls.append(cmd)
                        or subprocess.CompletedProcess(cmd, 0)), \
             contextlib.redirect_stdout(out):
            try:
                self.beacon.cmd_refresh_iterm_profiles(
                    self.beacon.argparse.Namespace(remigrate=remigrate))
            except SystemExit as e:
                return e.code, out.getvalue() + str(e.code)
        return 0, out.getvalue()

    def test_refresh_reports_profiles_iterm_will_not_load(self):
        # The command's whole job is making the profiles current, and it can't:
        # iTerm2 skips the file each is written from. Reporting the write alone
        # is the failure it was silent about.
        code, out = self._refresh(["beacon"])
        self.assertNotEqual(code, 0)
        self.assertIn("beacon", out)
        self.assertIn("--remigrate", out)
        self.assertEqual(self.cli_calls, [],
                         "the restart is opt-in; advice must not quit iTerm2")

    def test_remigrate_hands_off_to_the_cli(self):
        code, _ = self._refresh(["beacon"], remigrate=True)
        self.assertEqual(code, 0)
        self.assertEqual(len(self.cli_calls), 1)
        self.assertIn("remigrate-profiles", self.cli_calls[0])

    def test_remigrate_is_not_reached_when_iterm_loads_them(self):
        self.assertEqual(self._refresh([], remigrate=True)[0], 0)
        self.assertEqual(self.cli_calls, [])

    def test_refresh_is_clean_when_iterm_loads_them(self):
        self.assertEqual(self._refresh([])[0], 0)

    def test_refresh_is_clean_when_the_check_does_not_apply(self):
        # An iTerm2 that has never run 3.7.0 answers None, which is not a fault.
        self.assertEqual(self._refresh(None)[0], 0)

    def test_refresh_exits_nonzero_when_the_write_fails(self):
        with mock.patch.object(self.beacon, "_is_iterm_installed", return_value=True), \
             mock.patch.object(self.beacon, "install_dynamic_profile",
                               return_value=(False, "failed to write")):
            with self.assertRaises(SystemExit) as cm:
                self.beacon.cmd_refresh_iterm_profiles(self.beacon.argparse.Namespace())
        self.assertIn("failed to write", str(cm.exception))

    def _layout(self, write=False, yes=False, keys=None, rc=0):
        """Run `beacon layout`, returning the argv and env handed to the CLI."""
        seen = {}

        def fake_run(cmd, **kw):
            seen["cmd"], seen["env"] = cmd, kw.get("env") or {}
            return types.SimpleNamespace(returncode=rc)
        with mock.patch.object(self.beacon, "_is_iterm_installed", return_value=True), \
             mock.patch.object(self.beacon.subprocess, "run", side_effect=fake_run), \
             self.assertRaises(SystemExit) as cm:
            self.beacon.cmd_layout(self.beacon.argparse.Namespace(
                write=write, yes=yes, keys=keys))
        seen["code"] = cm.exception.code
        return seen

    def test_layout_requires_iterm(self):
        with mock.patch.object(self.beacon, "_is_iterm_installed", return_value=False):
            with self.assertRaises(SystemExit) as cm:
                self.beacon.cmd_layout(self.beacon.argparse.Namespace(
                    write=False, yes=False, keys=None))
        self.assertIn("iTerm2", str(cm.exception))

    def test_layout_audits_by_default(self):
        seen = self._layout()
        self.assertEqual(seen["cmd"][-11:], ["configure", "--tab-style", "minimal", "--tab-font-size", "16", "--tab-vertical-padding", "0", "--pane-title-bar", "off", "--rich-tabs", "off"])
        self.assertNotIn("--write", seen["cmd"])

    def test_layout_passes_its_flags_through(self):
        seen = self._layout(write=True, yes=True, keys="HideTab,TabViewType")
        self.assertEqual(seen["cmd"][-15:],
                         ["configure", "--tab-style", "minimal", "--tab-font-size", "16", "--tab-vertical-padding", "0", "--pane-title-bar", "off", "--rich-tabs", "off",
                          "--write", "--yes", "--keys", "HideTab,TabViewType"])

    def test_layout_tells_the_cli_which_command_to_advertise(self):
        # Otherwise the advice names beacon-iterm, which is the whole reason a
        # user never finds the layout settings from the command they type.
        seen = self._layout()
        self.assertEqual(seen["env"].get("BEACON_LAYOUT_COMMAND"), "beacon layout")

    def test_layout_exits_with_the_audits_status(self):
        # The audit signals drift by exiting non-zero; swallowing that would
        # make `beacon layout` useless as a check.
        self.assertEqual(self._layout(rc=1)["code"], 1)
        self.assertEqual(self._layout(rc=0)["code"], 0)


class ShellNamesNoTerminal(unittest.TestCase):
    """§6.5: the shell draws its session with sequences every terminal takes,
    so its source names no terminal and none of the iTerm2 adapter's controls.
    The plugin's slots stay the plugin's (BADGE-02)."""

    def setUp(self):
        self.shell = (REPO_ROOT / "shell" / "beacon.zsh").read_text(encoding="utf-8")

    def test_no_terminal_specific_control_remains(self):
        for gone in ("1337", "ITERM_SESSION_ID", "beacon-iterm", "set-name",
                     "SetUserVar", "SetProfile", "TERM_PROGRAM", "engaged-"):
            with self.subTest(symbol=gone):
                self.assertNotIn(gone, self.shell)

    def test_the_prompt_path_resolves_no_url(self):
        # A reintroduced resolve here would put python and a forge on every
        # prompt redraw.
        for gone in (r"resolve-url", r"_beacon_resolve_url", r"\bgh\s", r"\bglab\b"):
            with self.subTest(symbol=gone):
                self.assertNotRegex(self.shell, gone)


@unittest.skipUnless(shutil.which("zsh") and hasattr(os, "fork"),
                     "the shell snippet needs zsh and a pty")
class ShellDrawsItsSession(unittest.TestCase):
    """§6.5 / TITLE-01 / STATE-04: a plain shell, in a terminal that is not
    iTerm2, sources the snippet, runs `beacon`, and draws the state at its
    prompt. Run for real in a pty: the snippet's whole contract is what reaches
    the terminal, and the session it reads must be the one `beacon` wrote."""

    # What a plain shell's environment doesn't carry: no Claude session, and no
    # terminal the snippet could special-case.
    _NOT_A_PLAIN_SHELL = ("CLAUDE_CODE_SESSION_ID", "CLAUDECODE", "ITERM_SESSION_ID",
                          "ITERM_PROFILE", "TERM_PROGRAM", "LC_TERMINAL")

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.tmp = Path(self._tmp.name)
        (self.tmp / "home").mkdir()
        self.beacon = _load_beacon(self.tmp / "data")
        self.modes = self.beacon.MODE_SPECS

    def zsh(self, script: str) -> str:
        """Run `script` in zsh on a fresh pty after sourcing the snippet, and
        return what the terminal received. `beacon` is this checkout's script."""
        import pty
        child_env = dict(os.environ)
        for name in self._NOT_A_PLAIN_SHELL:
            child_env.pop(name, None)
        # A fresh HOME keeps `beacon` from adopting the developer's 2.x state.
        child_env.update(HOME=str(self.tmp / "home"), BEACON_DATA_DIR=str(self.tmp / "data"),
                         XDG_CONFIG_HOME=str(self.tmp / "xdg"), TERM="xterm-256color")
        prelude = (f'beacon() {{ {shlex.quote(sys.executable)} '
                   f'{shlex.quote(str(BEACON_PATH))} "$@" }}\n'
                   f'source {shlex.quote(str(REPO_ROOT / "shell" / "beacon.zsh"))} || exit 9\n'
                   f'cd {shlex.quote(str(self.tmp))}\n'
                   "PS1='%# '\n"
                   'drawn() { _beacon_precmd; print -r -- "PS1<$PS1>" }\n')
        pid, fd = pty.fork()
        if pid == 0:
            os.execvpe("zsh", ["zsh", "-f", "-c", prelude + script], child_env)
        out = b""
        while True:
            try:
                chunk = os.read(fd, 65536)
            except OSError:
                break
            if not chunk:
                break
            out += chunk
        _, status = os.waitpid(pid, 0)
        os.close(fd)
        text = out.decode("utf-8", "replace")
        self.assertEqual(os.waitstatus_to_exitcode(status), 0, text)
        return text

    @staticmethod
    def titles(out: str) -> list[str]:
        return re.findall(r"\x1b\]0;(.*?)\x07", out)

    @staticmethod
    def prompts(out: str) -> list[str]:
        return re.findall(r"PS1<(.*?)>\r?\n", out, re.S)

    def ribbons(self, out: str) -> list[tuple[str, str]]:
        """The filled mode segment ending each drawn prompt, as (band, text)."""
        found = []
        for ps1 in self.prompts(out):
            m = re.search(r"\(%\{\x1b\[48;2;([\d;]+)m\x1b\[38;2;[\d;]+m%\} (.*?) %\{\x1b\[0m%\}\) \Z", ps1, re.S)
            if m:
                found.append(m.groups())
        return found

    def band(self, hex6: str) -> str:
        return self.beacon._sgr_rgb(hex6)

    def test_a_pause_typed_in_the_shell_is_drawn_at_its_prompt(self):
        # The parity that matters: `beacon` keys the shell's session on its
        # terminal, and the snippet hashes the same terminal to read it.
        out = self.zsh('beacon set project acme; beacon pause "waiting on VPN"; drawn')
        spec = self.modes["pause"]
        self.assertEqual(self.titles(out)[-1], f"{spec['glyph']} acme")
        self.assertEqual(self.ribbons(out),
                         [(self.band(spec["band"]), f"{spec['glyph']} {spec['label']} · waiting on VPN")])

    def test_the_title_carries_the_task_and_floors_to_the_cwd(self):
        out = self.zsh('beacon set task "tidy shell"; drawn')
        self.assertTrue(self.titles(out)[-1].endswith(f"{self.tmp.name} · tidy shell"),
                        self.titles(out))
        self.assertNotIn("\x1b[48;2;", out, "no mode, no ribbon")

    def test_a_note_reads_back_verbatim(self):
        note = 'ship v4 — ü "quoted" back\\slash'
        out = self.zsh(f'beacon release {shlex.quote(note)}; drawn')
        spec = self.modes["release"]
        self.assertEqual(self.ribbons(out)[-1][1], f"{spec['glyph']} {spec['label']} · {note}")

    def test_control_characters_never_reach_the_title(self):
        # A BEL would end the OSC early and spill the rest onto the screen.
        out = self.zsh("beacon set project $'ac\\ame\\e[31m'; drawn")
        self.assertEqual(self.titles(out)[-1], "acme[31m")

    def test_a_mode_without_a_band_prints_its_line_unfilled(self):
        spec = self.modes["retro"]
        self.assertNotIn("band", spec)
        out = self.zsh('beacon retro; drawn')
        self.assertEqual(self.prompts(out)[-1], f"%# ({spec['glyph']} {spec['label']}) ")
        self.assertEqual(self.ribbons(out), [])

    def test_the_sweeps_park_takes_its_own_look(self):
        # STATE-16: a derived park never passes for a deliberate one. The file
        # is the one write_mode writes for the sweep.
        self.beacon._PANE.hash = "sweep-sample"
        self.addCleanup(setattr, self.beacon._PANE, "hash", None)
        self.beacon.write_mode("pause", by=self.beacon.PARKED_BY)
        written = self.beacon._state_path("mode").read_text(encoding="utf-8")
        out = self.zsh(f'print -r -- {shlex.quote(written)} > "$_BEACON_STATE.mode"; drawn')
        look = self.beacon._mode_spec("pause", self.beacon.PARKED_BY)
        self.assertEqual(self.ribbons(out), [(self.band(look["band"]), f"{look['glyph']} {look['label']}")])

    def test_sourcing_into_an_empty_session_is_silent(self):
        # The common case: nothing to clear. Any output here lands in the
        # user's terminal on every new shell.
        out = self.zsh("print -r SOURCED")
        before = out[:out.index("SOURCED")]
        self.assertNotRegex(before, r"beacon\.zsh|zf_rm|not enough arguments|error", before)

    def test_a_new_shell_starts_its_session_fresh(self):
        # The device is recycled for the next terminal once its last shell
        # exits; that terminal must not inherit the earlier shell's pause.
        # The next shell is a nested one here, so it is certain to get the
        # same device.
        snippet = shlex.quote(str(REPO_ROOT / "shell" / "beacon.zsh"))
        out = self.zsh('beacon pause "gone home"; beacon set task stale; '
                       '[[ -e $_BEACON_STATE.mode ]] && print -r BEFORE; '
                       f'zsh -f -c "source {snippet}; _beacon_precmd"; '
                       '[[ -e $_BEACON_STATE.mode ]] || print -r AFTER')
        self.assertIn("BEFORE", out)
        self.assertIn("AFTER", out)
        self.assertEqual(self.ribbons(out), [])
        self.assertNotIn("stale", "".join(self.titles(out)))

    def test_an_unknown_mode_reads_as_the_dev_cycle(self):
        out = self.zsh("mkdir -p ${_BEACON_STATE:h}; "
                       "print -r -- '{\"name\": \"warp\"}' > \"$_BEACON_STATE.mode\"; drawn")
        self.assertEqual(self.ribbons(out), [])
        self.assertNotIn("warp", "".join(self.titles(out)))

    def test_the_next_command_resumes_a_pause_and_beacon_does_not(self):
        # STATE-04 for a shell: the command that set or reads the pause keeps
        # it, and any other command run after it leaves it.
        out = self.zsh(
            'beacon pause; drawn; '
            '_beacon_preexec "beacon show"; [[ -e $_BEACON_STATE.mode ]] && print -r KEPT; '
            '_beacon_preexec "ls -la"; [[ -e $_BEACON_STATE.mode ]] || print -r LEFT')
        self.assertIn("KEPT", out)
        self.assertIn("LEFT", out)

    def test_a_mode_that_persists_survives_the_next_command(self):
        out = self.zsh(
            'beacon done; drawn; '
            '_beacon_preexec "ls"; [[ -e $_BEACON_STATE.mode ]] && print -r KEPT')
        self.assertIn("KEPT", out)

    def test_the_title_is_resent_over_another_writers(self):
        # A framework titling the running command, or a program's exit, leaves
        # its own title up; beacon's state hasn't changed, and it sends again.
        out = self.zsh("drawn; printf '\\e]0;z\\a'; drawn")
        titles = self.titles(out)
        self.assertEqual(titles[-2], "z")
        self.assertEqual(titles[-1], titles[0])

    def test_a_command_starting_puts_the_title_back(self):
        out = self.zsh("drawn; printf '\\e]0;z\\a'; _beacon_preexec 'z src'")
        self.assertEqual(self.titles(out)[-1], self.titles(out)[0])

    def test_beacons_hooks_run_after_other_title_writers(self):
        # oh-my-zsh's termsupport titles the running command at preexec and the
        # directory at precmd; whichever hook runs last owns the title.
        out = self.zsh("other() { :; }; add-zsh-hook precmd other; add-zsh-hook preexec other; "
                       "_beacon_preexec ls; _beacon_precmd; "
                       'print -r -- "HOOKS<$precmd_functions|$preexec_functions>"')
        hooks = re.search(r"HOOKS<(.*?)>", out).group(1)
        self.assertEqual(hooks, "other _beacon_precmd|other _beacon_preexec")

    def test_the_segment_follows_the_users_own_prompt_on_its_line(self):
        out = self.zsh('beacon pause idle; drawn')
        spec = self.modes["pause"]
        self.assertTrue(self.prompts(out)[-1].startswith("%# (%{"), self.prompts(out))
        self.assertNotIn("\n", self.prompts(out)[-1])
        self.assertEqual(self.ribbons(out)[-1][1], f"{spec['glyph']} {spec['label']} · idle")

    def test_every_redraw_carries_it_and_leaving_the_mode_takes_it_out(self):
        # It is in PS1, so a clear or Ctrl+L redraws it; swapped, never stacked.
        out = self.zsh('beacon pause; drawn; drawn; beacon status dev; drawn')
        first, second, after = self.prompts(out)
        self.assertEqual(first, second)
        self.assertEqual(after, "%# ")

    def test_a_theme_that_rebuilds_the_prompt_gets_the_segment_back(self):
        out = self.zsh("beacon pause; drawn; PS1='> '; drawn")
        self.assertTrue(self.prompts(out)[-1].startswith("> (%{"), self.prompts(out))
        self.assertEqual(len(self.ribbons(out)), 2)

    def test_a_note_is_never_expanded_by_the_prompt(self):
        # `%` is a prompt escape, and promptsubst would run `$(...)` at every
        # prompt; the note must print as typed and run nothing.
        note = '100% $(touch pwned) `touch pwned2` ${HOME} back\\slash'
        out = self.zsh(f'setopt promptsubst; beacon pause {shlex.quote(note)}; _beacon_precmd; '
                       'print -rP -- "SHOWN<$PS1>"')
        shown = re.search(r"SHOWN<(.*?)>\r?\n", out, re.S).group(1)
        self.assertIn(note, shown)
        self.assertFalse((self.tmp / "pwned").exists())
        self.assertFalse((self.tmp / "pwned2").exists())


@unittest.skipIf(sys.platform == "win32",
                 "the project's Claude Code hooks are bash scripts for a POSIX checkout")
@unittest.skipUnless(shutil.which("jq"), "jq is not installed")
class PanelTileParityHook(unittest.TestCase):
    """The project's Stop hook refuses, once, a branch that changes the status
    panel without the tab stack tiles that redraw it (WIP-19), so the two
    renderers can't drift apart unnoticed. Run against a scratch repo shaped
    like this one, since the hook reads the branch's diff from main."""

    HOOK = REPO_ROOT / ".claude" / "hooks" / "panel-tile-parity.sh"

    def setUp(self):
        self.repo = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.repo)
        for rel in ("hooks/status-panel.tsx", "dashboard/index.html"):
            (self.repo / rel).parent.mkdir(parents=True, exist_ok=True)
            (self.repo / rel).write_text("a\n", encoding="utf-8")
        git = ["git", "-c", "user.name=t", "-c", "user.email=t@example.com", "-c", "commit.gpgsign=false"]
        for args in (["init", "-q", "-b", "main"], ["add", "-A"], ["commit", "-qm", "init"], ["checkout", "-qb", "feat"]):
            subprocess.run(git + args, cwd=self.repo, check=True, capture_output=True)

    def stop(self, **payload):
        r = subprocess.run(["bash", str(self.HOOK)], cwd=self.repo, input=json.dumps(payload),
                           capture_output=True, text=True, check=True)
        return json.loads(r.stdout) if r.stdout.strip() else None

    def touch(self, rel):
        with (self.repo / rel).open("a", encoding="utf-8") as f:
            f.write("b\n")

    def test_a_branch_that_touches_neither_stops(self):
        self.assertIsNone(self.stop())

    def test_a_panel_change_without_the_tiles_is_refused_with_the_reason(self):
        self.touch("hooks/status-panel.tsx")
        verdict = self.stop()
        self.assertEqual(verdict["decision"], "block")
        self.assertIn("dashboard/index.html", verdict["reason"])

    def test_the_second_stop_goes_through(self):
        self.touch("hooks/status-panel.tsx")
        self.assertIsNone(self.stop(stop_hook_active=True))

    def test_a_panel_change_with_the_tiles_stops(self):
        self.touch("hooks/status-panel.tsx")
        self.touch("dashboard/index.html")
        self.assertIsNone(self.stop())


class PendingAttentionPaintsBlocked(BeaconTest):
    """BADGE-09a: the pending-attention marker forces the blocked (red) color
    state via OSC, regardless of the prompt subtype — beacon no longer
    distinguishes permission from idle on the pane (the watermark is gone)."""

    def test_pending_attention_emits_blocked_hex(self):
        self.beacon.apply({
            **_base_state(), "activity": "blocked", "pending_attention": True,
        })
        self.assertIn(("badge-color", self.beacon.COLOR_PALETTE["blocked"]), self.cli_calls)
        self.assertIn(("tab-color", self.beacon._tab_hex("blocked")), self.cli_calls)
        self.assertEqual(
            [c for c in self.cli_calls if c[0] == "set-profile" and c[1] != "beacon"],
            [],
            "No per-state profile switch — blocked is an OSC color",
        )


class ModeNoteStaysOffLineOne(BeaconTest):
    """Line 1 of the tab carries the mode's glyph and nothing more: it is shared
    with the OS window title and cannot differ between them, so a note has no
    room there (TITLE-06). The note's surfaces are the status line (STATUS-01)
    and, while the session is stood down, line 2 (TITLE-05a — see
    StoodDownModeNoteOnLineTwo). The pane paints the mode's profile and the
    activity's color, and no retired bg-image/note/clear-screen overlay."""

    def test_paused_leads_title_glyph_and_keeps_the_note_off_line_one(self):
        self.beacon.apply({**_base_state(), "activity": "working"})
        self.cli_calls.clear()
        self.beacon.apply({
            **_base_state(), "mode": "pause", "note": "leaving for lunch",
        })
        # TITLE-06: the mode's glyph leads line 1, and the note does not follow it.
        self.assertIn(("uservar", "beacon_title_prefix", "⏸ "), self.cli_calls)
        self.assertEqual(
            [c for c in self.cli_calls
             if c[:2] == ("uservar", "beacon_project") and "lunch" in c[2]],
            [],
            "the note must not reach line 1, which the window title shares",
        )
        self.assertEqual(
            [c for c in self.cli_calls
             if c[:2] == ("uservar", "beacon_task") and "lunch" in c[2]],
            [],
            "BADGE-11: the badge overlays output — never a home for free text",
        )
        for verb in ("bg-image", "note", "clear-screen"):
            self.assertEqual(
                [c for c in self.cli_calls if c[0] == verb], [],
                f"a note must not emit {verb} (overlay retired)",
            )

    def test_leaving_the_mode_clears_the_title_glyph(self):
        self.beacon.apply({**_base_state(), "mode": "pause", "note": "brb"})
        self.cli_calls.clear()
        self.beacon.apply({**_base_state(), "activity": "working"})
        self.assertIn(("uservar", "beacon_title_prefix", self.beacon.DEV_TITLE_LEAD),
                      self.cli_calls)

    def test_note_alone_moves_no_surface(self):
        # Adding a note without moving either axis is data-only.
        self.beacon.apply({**_base_state(), "mode": "pause", "note": ""})
        self.cli_calls.clear()

        self.beacon.apply({
            **_base_state(), "mode": "pause", "note": "bg refresh ~30 min",
        })

        self.assertEqual(
            [c for c in self.cli_calls if c[0] == "set-profile"], [],
            "neither axis moved → no profile swap; the note is data",
        )
        # The color is re-emitted every render, but at the hex the axes already
        # resolved to — a note cannot move it.
        self.assertEqual(
            [c for c in self.cli_calls if c[0] == "tab-color"],
            [("tab-color", self.beacon._tab_hex("idle"))],
        )


class StoodDownModeNoteOnLineTwo(BeaconTest):
    """TITLE-05a: while the session is stood down (`pause`, `done` — STATE-15),
    line 2 of the tab carries the mode's note in place of the task.

    The note's other home, the status line, exists only in the focused pane —
    the same weakness that makes the glyph rather than the pane background the
    mode's cross-tab surface. A halted session has no live task to displace, so
    the slot is empty in exactly the sessions that carry a note."""

    def _line_two(self):
        return [c[2] for c in self.cli_calls if c[:2] == ("uservar", "beacon_task_nl")]

    def test_pause_note_fills_line_two(self):
        self.beacon.write_mode("pause", "out for lunch")
        self.beacon.render()
        self.assertEqual(self._line_two(), ["\n  out for lunch"])

    def test_done_note_fills_line_two_that_state_12_blanked(self):
        self.beacon.write_state("override.task", "perms")
        self.beacon.write_mode("done", "handed off, CI green")
        self.beacon.render()
        # STATE-12 still suppresses the task on the badge's single line; the note
        # is what now occupies the second line it left empty.
        self.assertEqual(self._line_two(), ["\n  handed off, CI green"])
        self.assertEqual(
            [c[2] for c in self.cli_calls if c[:2] == ("uservar", "beacon_task")], [""],
        )

    def test_an_active_phase_keeps_its_task_on_line_two(self):
        self.beacon.write_state("override.task", "perms")
        for mode in ("release", "retro"):
            with self.subTest(mode=mode):
                self.cli_calls.clear()
                self.beacon.remove_state("resolved")
                self.beacon.write_mode(mode, "v2.5.0")
                self.beacon.render()
                self.assertEqual(
                    self._line_two(), ["\n  perms"],
                    "release / retro are working phases — the task is live "
                    "information and the note keeps its status-line home",
                )

    def test_a_stood_down_mode_without_a_note_leaves_the_slot_alone(self):
        self.beacon.write_state("override.task", "perms")
        self.beacon.write_mode("pause", "")
        self.beacon.render()
        self.assertEqual(self._line_two(), ["\n  perms"])

    def test_leaving_the_mode_restores_the_task(self):
        self.beacon.write_state("override.task", "perms")
        self.beacon.write_mode("pause", "out for lunch")
        self.beacon.render()
        self.cli_calls.clear()
        self.beacon.write_mode(self.beacon.DEV_MODE)
        self.beacon.render()
        self.assertEqual(
            self._line_two(), ["\n  perms"],
            "presentation-only, like STATE-12: nothing deleted the override",
        )
        self.assertEqual(self.beacon.read_state("override.task"), "perms")


class IdlePromptOnAStoodDownSession(BeaconTest):
    """HOOK-03d: an `idle_prompt` on a session stood down on purpose reports
    nothing its user doesn't know — it is idle *because* they parked or finished
    it, and since a halted session sits at an idle prompt by definition the timer
    is guaranteed to fire, making red the resting state of every parked tab.

    Not a precedence rule between the axes (RES-06): a `permission_prompt` still
    paints red in every mode, and what is dropped is one uninformative
    observation, not the activity axis losing an argument to the mode."""

    def _notify(self, kind):
        args = mock.Mock(event="Notification")
        payload = json.dumps({"notification_type": kind})
        with mock.patch.object(sys, "stdin", io.StringIO(payload)):
            self.beacon.cmd_hook(args)

    def test_idle_prompt_is_dropped_while_stood_down(self):
        for mode in ("pause", "done"):
            with self.subTest(mode=mode):
                self.beacon.remove_state("activity")
                self.beacon.remove_state("pending-attention")
                self.beacon.write_mode(mode, "")
                self._notify("idle_prompt")
                self.assertIsNone(self.beacon.read_state("activity"))
                self.assertIsNone(self.beacon.read_state("pending-attention"))

    def test_idle_prompt_still_lands_in_an_active_phase(self):
        for mode in ("dev", "release", "retro"):
            with self.subTest(mode=mode):
                self.beacon.remove_state("activity")
                self.beacon.write_mode(mode, "")
                self._notify("idle_prompt")
                self.assertEqual(self.beacon.read_activity(), "blocked")
                self.assertEqual(self.beacon.read_state("pending-attention"), "1")

    def test_permission_prompt_lands_in_every_mode(self):
        for mode in ("pause", "done", "release", "dev"):
            with self.subTest(mode=mode):
                self.beacon.remove_state("activity")
                self.beacon.write_mode(mode, "")
                self._notify("permission_prompt")
                self.assertEqual(
                    self.beacon.read_activity(), "blocked",
                    "Claude is blocked on a decision the user does not know about",
                )


class NotificationKindsAreReadFromThePayload(BeaconTest):
    """HOOK-03: one unmatched hook for every kind, told apart by the payload's
    `notification_type`. Matching in the wiring instead hid every kind the
    wiring didn't name — an MCP elicitation, a parked worker, a stalled
    message — while the session sat blocked on the user."""

    def _notify(self, kind):
        payload = json.dumps({"notification_type": kind})
        with mock.patch.object(sys, "stdin", io.StringIO(payload)):
            self.beacon.cmd_hook(mock.Mock(event="Notification"))

    def test_every_attention_kind_blocks(self):
        for kind in sorted(self.beacon.ATTENTION_NOTIFICATIONS):
            with self.subTest(kind=kind):
                self.beacon.remove_state("activity")
                self.beacon.remove_state("pending-attention")
                self._notify(kind)
                self.assertEqual(self.beacon.read_activity(), "blocked")
                self.assertIsNotNone(self.beacon.read_state("pending-attention"))

    def test_a_finished_event_paints_nothing(self):
        # These report something that already happened. Red is the one color
        # that claims the user's attention; a session nobody is waiting on
        # wearing it is what stops it meaning anything.
        for kind in ("auth_success", "agent_completed", "push_notification",
                     "computer_use_enter", "computer_use_exit",
                     "quota_auto_resume_fired"):
            with self.subTest(kind=kind):
                self.beacon.remove_state("activity")
                self.beacon.remove_state("pending-attention")
                self._notify(kind)
                self.assertIsNone(self.beacon.read_state("activity"))
                self.assertIsNone(self.beacon.read_state("pending-attention"))

    def test_another_sessions_block_is_not_this_panes(self):
        # The teammate kinds report that a *worker* is parked. `activity`
        # describes the pane the hook fires in, whose own turn is still running.
        for kind in ("worker_permission_prompt", "agent_needs_input"):
            with self.subTest(kind=kind):
                self.beacon.remove_state("activity")
                self.beacon.remove_state("pending-attention")
                self._notify(kind)
                self.assertIsNone(self.beacon.read_state("activity"))
                self.assertIsNone(self.beacon.read_state("pending-attention"))

    def test_an_unknown_kind_paints_nothing(self):
        # The allowlist's whole point: a kind Claude Code adds later waits for
        # beacon to decide what it means rather than defaulting to red.
        self._notify("a_kind_from_a_later_release")
        self.assertIsNone(self.beacon.read_state("activity"))
        self.assertIsNone(self.beacon.read_state("pending-attention"))

    def test_a_payload_with_no_kind_paints_nothing(self):
        with mock.patch.object(sys, "stdin", io.StringIO("{}")):
            self.beacon.cmd_hook(mock.Mock(event="Notification"))
        self.assertIsNone(self.beacon.read_state("activity"))

    def test_the_hook_is_wired_unmatched(self):
        # A matcher would scope the hook to one kind, which is the wiring this
        # replaced. The handler reads the kind, so the wiring carries them all.
        wiring = json.loads(
            (REPO_ROOT / "hooks" / "hooks.json").read_text(encoding="utf-8"))
        entries = wiring["hooks"]["Notification"]
        self.assertEqual(len(entries), 1)
        self.assertNotIn("matcher", entries[0])
        for h in entries[0]["hooks"]:
            self.assertNotIn("--kind", h["command"])


class BlocksRecordWhatTheyWaitOn(BeaconTest):
    """HOOK-03g: the pending-attention marker records whether the block is a
    question or a permission, which PermissionRequest names by tool and the
    Notification that follows it does not."""

    def _hook(self, event, **payload):
        with mock.patch.object(sys, "stdin", io.StringIO(json.dumps(payload))):
            self.beacon.cmd_hook(mock.Mock(event=event, kind=""))

    def test_a_question_tool_is_a_question(self):
        for tool in sorted(self.beacon.QUESTION_TOOLS):
            with self.subTest(tool=tool):
                self._hook("PermissionRequest", tool_name=tool, tool_input={})
                self.assertEqual(self.beacon.read_attention_kind(), "question")

    def test_any_other_tool_is_a_permission(self):
        self._hook("PermissionRequest", tool_name="Bash", tool_input={"command": "ls"})
        self.assertEqual(self.beacon.read_attention_kind(), "permission")

    def test_the_late_permission_prompt_keeps_the_kind_already_named(self):
        # Measured: a question card raises PermissionRequest(AskUserQuestion),
        # then a `permission_prompt` Notification six seconds later.
        self._hook("PermissionRequest", tool_name="AskUserQuestion", tool_input={})
        self._hook("Notification", notification_type="permission_prompt")
        self.assertEqual(self.beacon.read_attention_kind(), "question")

    def test_a_permission_prompt_alone_is_a_permission(self):
        self._hook("Notification", notification_type="permission_prompt")
        self.assertEqual(self.beacon.read_attention_kind(), "permission")

    def test_an_elicitation_is_a_question(self):
        self._hook("Notification", notification_type="elicitation_dialog")
        self.assertEqual(self.beacon.read_attention_kind(), "question")

    def test_an_idle_prompt_blocks_with_no_kind(self):
        with mock.patch.object(self.beacon, "_tab_look", return_value="legacy"):
            self._hook("Notification", notification_type="idle_prompt")
        self.assertEqual(self.beacon.read_activity(), "blocked")
        self.assertIsNone(self.beacon.read_attention_kind())

    def test_the_next_tool_clears_the_kind_with_the_marker(self):
        self._hook("PermissionRequest", tool_name="AskUserQuestion", tool_input={})
        self._hook("PreToolUse", tool_name="Bash", tool_input={})
        self.assertIsNone(self.beacon.read_attention_kind())

    def _rejected_then_idle(self, look: str):
        # Rejecting the prompt interrupts the turn, which fires no hook; the
        # idle timer's Notification about a minute later is the next one.
        self.beacon.write_state("iterm_session_id", "PANE-GUID")
        self._hook("PermissionRequest", tool_name="Bash", tool_input={"command": "rm -rf build"})
        with mock.patch.object(self.beacon, "_tab_look", return_value=look):
            self._hook("Notification", notification_type="idle_prompt")

    def test_an_idle_prompt_ends_a_rejected_permission_under_the_modern_look(self):
        self._rejected_then_idle("modern")
        self.assertIsNone(self.beacon.read_state("pending-attention"))
        self.assertEqual(self.beacon.read_activity(), "idle")
        self.assertNotEqual(self.beacon.resolve()["kind"], "permission")

    def test_an_idle_prompt_ends_a_rejected_permission_under_the_legacy_look(self):
        self._rejected_then_idle("legacy")
        self.assertIsNone(self.beacon.read_attention_kind())
        self.assertEqual(self.beacon.read_state("pending-attention"), self.beacon.UNKNOWN_ATTENTION)

    def test_an_idle_prompt_with_nothing_pending_changes_nothing_under_the_modern_look(self):
        self.beacon.write_state("iterm_session_id", "PANE-GUID")
        self.beacon.write_state("activity", "idle")
        with mock.patch.object(self.beacon, "_tab_look", return_value="modern"):
            self._hook("Notification", notification_type="idle_prompt")
        self.assertEqual(self.beacon.read_activity(), "idle")
        self.assertEqual(self.cli_calls, [])

    def test_a_permission_prompt_after_a_permission_request_keeps_its_kind(self):
        self._hook("PermissionRequest", tool_name="Bash", tool_input={})
        self._hook("Notification", notification_type="permission_prompt")
        self.assertEqual(self.beacon.read_attention_kind(), "permission")
        self.assertEqual(self.beacon.read_activity(), "blocked")

    def test_the_fleet_record_and_show_carry_the_kind(self):
        self._hook("PermissionRequest", tool_name="Bash", tool_input={})
        self.assertEqual(self.beacon.resolve()["kind"], "permission")


class ATurnStoppedOnAnApiError(BeaconTest):
    """HOOK-16: Claude Code fires StopFailure in place of Stop when a turn ends
    on an API error. Without it the session read `working` until the next
    prompt."""

    def _hook(self, event, **payload):
        with mock.patch.object(sys, "stdin", io.StringIO(json.dumps(payload))):
            self.beacon.cmd_hook(mock.Mock(event=event, kind=""))

    def test_it_reads_error_and_paints_red(self):
        self._hook("PreToolUse", tool_name="Bash", tool_input={})
        self._hook("StopFailure", error="rate_limit", error_details="429 Too Many Requests")
        self.assertEqual(self.beacon.read_activity(), "error")
        self.assertEqual(self.beacon.read_stop_error(), "rate_limit")
        self.assertEqual(self.beacon._color_state_for({"activity": "error"}), "blocked")

    def test_it_ends_a_pending_block(self):
        self._hook("PermissionRequest", tool_name="Bash", tool_input={})
        self._hook("StopFailure", error="overloaded")
        self.assertIsNone(self.beacon.read_state("pending-attention"))

    def test_the_next_prompt_moves_on_and_drops_the_error(self):
        self._hook("StopFailure", error="server_error")
        self._hook("UserPromptSubmit", prompt="try again")
        self.assertEqual(self.beacon.read_activity(), "working")
        self.assertIsNone(self.beacon.read_stop_error())

    def test_a_missing_type_reads_unknown(self):
        self._hook("StopFailure")
        self.assertEqual(self.beacon.read_stop_error(), "unknown")

    def test_resolve_and_the_fleet_record_carry_the_type(self):
        self._hook("StopFailure", error="authentication_failed")
        self.assertEqual(self.beacon.resolve()["stop_error"], "authentication_failed")

    def test_clear_drops_the_sticky_red(self):
        self._hook("StopFailure", error="rate_limit")
        self.beacon._disengage()
        self.assertEqual(self.beacon.read_activity(), "idle")

    def test_it_is_wired(self):
        wiring = json.loads((REPO_ROOT / "hooks" / "hooks.json").read_text())
        commands = [h["command"] for e in wiring["hooks"]["StopFailure"] for h in e["hooks"]]
        self.assertTrue(any(c.endswith("hook StopFailure") for c in commands))


class ATurnEndedWithBackgroundWorkRunning(BeaconTest):
    """HOOK-02a: a Stop whose payload lists running background tasks reads
    `background`, painted idle, until a Stop arrives with none running."""

    SHELL = {"id": "b1", "type": "shell", "status": "running", "command": "sleep 90"}
    AGENT = {"id": "a1", "type": "subagent", "status": "running", "agent_type": "general-purpose"}

    def _hook(self, event, **payload):
        with mock.patch.object(sys, "stdin", io.StringIO(json.dumps(payload))):
            self.beacon.cmd_hook(mock.Mock(event=event, kind=""))

    def test_it_reads_background_and_paints_idle(self):
        self._hook("Stop", background_tasks=[self.SHELL, self.AGENT], session_crons=[])
        self.assertEqual(self.beacon.read_activity(), "background")
        self.assertEqual(self.beacon.read_background_count(), 2)
        self.assertEqual(self.beacon._color_state_for({"activity": "background"}), "idle")

    def test_a_stop_with_nothing_running_reads_idle(self):
        self._hook("Stop", background_tasks=[self.SHELL])
        self._hook("Stop", background_tasks=[])
        self.assertEqual(self.beacon.read_activity(), "idle")
        self.assertIsNone(self.beacon.read_background_count())

    def test_only_running_tasks_count(self):
        self._hook("Stop", background_tasks=[self.SHELL, {**self.AGENT, "status": "completed"}])
        self.assertEqual(self.beacon.read_background_count(), 1)

    def test_a_pending_cron_alone_reads_idle(self):
        cron = {"id": "c1", "schedule": "*/5 * * * *", "recurring": True, "prompt": "check"}
        self._hook("Stop", background_tasks=[], session_crons=[cron])
        self.assertEqual(self.beacon.read_activity(), "idle")

    def test_the_wake_up_moves_on_and_drops_the_count(self):
        self._hook("Stop", background_tasks=[self.SHELL])
        self._hook("UserPromptSubmit", prompt="<task-notification>\n<task-id>b1</task-id>")
        self.assertEqual(self.beacon.read_activity(), "working")
        self.assertIsNone(self.beacon.read_background_count())

    def test_resolve_carries_the_count(self):
        self._hook("Stop", background_tasks=[self.SHELL])
        self.assertEqual(self.beacon.resolve()["background"], 1)

    def test_the_dev_tab_leads_with_an_hourglass(self):
        self.beacon.apply({**_base_state(), "activity": "background"})
        self.assertIn(("uservar", "beacon_title_prefix", self.beacon.BACKGROUND_TITLE_LEAD),
                      self.cli_calls)

    def test_a_declared_mode_keeps_its_glyph(self):
        lead = self.beacon._mode_glyph_for({"mode": "release", "activity": "background"})
        self.assertEqual(lead, f"{self.beacon.MODE_SPECS['release']['glyph']} ")


class ABlockedTabShowsItsKind(BeaconTest):
    """TITLE-06: a tab blocked on a question or a permission leads with that
    kind's glyph, `❓` or `🔒`, ahead of a declared mode's, and drops it when the
    block clears. The block paints no profile: the pane stays put."""

    def _blocked(self, kind, **extra):
        return {**_base_state(), "activity": "blocked", "pending_attention": True,
                "kind": kind, **extra}

    def test_each_kind_leads_with_its_glyph(self):
        for kind, lead in self.beacon.BLOCKED_TITLE_LEADS.items():
            with self.subTest(kind=kind):
                self.assertEqual(self.beacon._mode_glyph_for(self._blocked(kind)), lead)

    def test_the_lead_reaches_the_tab(self):
        self.beacon.apply({**_base_state(), "activity": "working"})
        self.cli_calls.clear()
        self.beacon.apply(self._blocked("permission"))
        prefixes = [c[2] for c in self.cli_calls if c[:2] == ("uservar", "beacon_title_prefix")]
        self.assertEqual(len(prefixes), 1)
        self.assertTrue(prefixes[0].endswith(self.beacon.BLOCKED_TITLE_LEADS["permission"]))

    def test_the_lead_clears_with_the_block(self):
        self.beacon.apply(self._blocked("question"))
        self.cli_calls.clear()
        self.beacon.apply({**_base_state(), "activity": "working"})
        prefixes = [c[2] for c in self.cli_calls if c[:2] == ("uservar", "beacon_title_prefix")]
        self.assertEqual(len(prefixes), 1)
        self.assertTrue(prefixes[0].endswith(self.beacon.DEV_TITLE_LEAD))

    def test_the_block_leads_ahead_of_a_declared_mode(self):
        for mode in self.beacon.MODE_SPECS:
            with self.subTest(mode=mode):
                lead = self.beacon._mode_glyph_for(self._blocked("permission", mode=mode))
                self.assertEqual(lead, self.beacon.BLOCKED_TITLE_LEADS["permission"])

    def test_the_mode_glyph_returns_when_the_block_clears(self):
        lead = self.beacon._mode_glyph_for({**_base_state(), "mode": "release"})
        self.assertEqual(lead, f"{self.beacon.MODE_SPECS['release']['glyph']} ")

    def test_a_block_of_unknown_kind_keeps_the_dev_lead(self):
        self.assertEqual(self.beacon._mode_glyph_for(self._blocked(None)),
                         self.beacon.DEV_TITLE_LEAD)

    def test_a_block_swaps_no_profile(self):
        for mode in (None, *self.beacon.MODE_SPECS):
            with self.subTest(mode=mode):
                self.beacon.apply({**_base_state(), "activity": "working", "mode": mode})
                self.cli_calls.clear()
                self.beacon.apply(self._blocked("question", mode=mode))
                self.assertNotIn("set-profile", [c[0] for c in self.cli_calls])


class TheStatusPanelDrawsThisSession(BeaconTest):
    """STATUS-01/06: the status panel reads this session's head row from
    `beacon status-panel`, the head row and the lines in one JSON object, so
    a poll costs one process."""

    def setUp(self):
        super().setUp()
        self.beacon.write_mode("pause", "back after standup")

    def _statusline(self):
        buf = io.StringIO()
        with mock.patch.object(self.beacon.sys, "stdin", io.StringIO("{}")), \
             contextlib.redirect_stdout(buf):
            sys.stdout.write("".join(line + "\n" for line in self.beacon._status_lines()))
        return buf.getvalue()

    def test_the_lines_print_with_nothing_to_turn_on(self):
        self.assertIn("back after standup", self._statusline())

    def test_the_head_row_names_this_session_alone(self):
        """STATUS-06: the head row comes from this session's own record,
        with no scan of the others and no `tack tree` read for its route."""
        self.beacon.write_state("anchor.project", "acme")
        self.beacon.write_state("anchor.cwd", "/src/acme")
        self.beacon.write_state("override.task", "widgets")
        buf = io.StringIO()
        with mock.patch.object(self.beacon, "collect_sessions") as scan, \
             mock.patch.object(self.beacon, "_bound_route_record", return_value={"route": "acme"}), \
             mock.patch.object(self.beacon, "_route_doc_for") as route, \
             contextlib.redirect_stdout(buf):
            self.beacon.cmd_status_panel(types.SimpleNamespace(session=None, root=None))
        [head] = buf.getvalue().splitlines()
        self.assertEqual(json.loads(head)["project"], "acme")
        self.assertEqual(json.loads(head)["task"], "widgets")
        self.assertEqual(json.loads(head)["mode"]["name"], "pause")
        # The paused ribbon carries the note, so line 1 doesn't repeat it.
        self.assertEqual(json.loads(head)["mode"]["note"], "back after standup")
        self.assertNotIn("back after standup", " ".join(json.loads(head)["lines"]))
        self.assertEqual(json.loads(head)["anchor_cwd"], self.beacon.read_state("anchor.cwd"))
        scan.assert_not_called()
        route.assert_not_called()

    def test_a_session_after_clear_sees_only_what_outlives_the_old_one(self):
        """STATUS-06: until the fresh start's wipe lands, the state is the
        ended session's, so the session asking gets the project, branch, and
        buttons alone."""
        self.beacon.write_state("claude_session_id", "sess-old")
        self.beacon.write_state("anchor.project", "acme")
        self.beacon.write_state("override.task", "widgets")
        own = self.beacon._status_panel_payload(asking="sess-old")
        self.assertEqual(own["task"], "widgets")
        self.assertEqual(own["mode"]["name"], "pause")
        self.assertIn("back after standup", own["mode"]["note"])
        fresh = self.beacon._status_panel_payload(asking="sess-new")
        self.assertEqual(fresh["project"], own["project"])
        self.assertIsNone(fresh["task"])
        self.assertIsNone(fresh["mode"])
        self.assertIsNone(fresh["review"])
        self.assertEqual(fresh["lines"], [])

    def test_a_new_session_started_elsewhere_draws_none_of_the_old_project(self):
        """STATUS-06: an ended session's project outlives a `/clear`, which
        starts in the same directory; a `claude` started somewhere else in the
        pane would show the old project until its hook lands, so it draws none,
        and the panel is told to read again soon."""
        here, elsewhere = tempfile.mkdtemp(), tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, here, True)
        self.addCleanup(shutil.rmtree, elsewhere, True)
        self.beacon.write_state("claude_session_id", "sess-old")
        self.beacon.write_state("anchor.cwd", here)
        self.beacon.write_state("anchor.project", "acme")
        cleared = self.beacon._status_panel_payload(asking="sess-new", root=here)
        self.assertEqual(cleared["project"], "acme")
        self.assertEqual(cleared["anchor_cwd"], here)
        self.assertTrue(cleared["settling"])
        moved = self.beacon._status_panel_payload(asking="sess-new", root=elsewhere)
        self.assertIsNone(moved["project"])
        self.assertIsNone(moved["branch"])
        self.assertIsNone(moved["anchor_cwd"])
        self.assertTrue(moved["settling"])
        own = self.beacon._status_panel_payload(asking="sess-old", root=elsewhere)
        self.assertEqual(own["project"], "acme")
        self.assertNotIn("settling", own)

    def test_the_head_links_and_colors_the_branch(self):
        """STATUS-06: the project and branch pages, and the branch's sync
        glyphs and sync slot, from local git at the anchor."""
        anchor = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, anchor, True)
        self.beacon.write_state("anchor.cwd", anchor)
        with mock.patch.object(self.beacon, "_detect_branch_info",
                               return_value=("↑2 fix-widget", "diverged", "↑2", "feature")), \
             mock.patch.object(self.beacon, "_git_remote_url_normalized",
                               return_value="https://github.com/acme/widgets"):
            head = self.beacon._status_panel_head()
        self.assertEqual(head["branch"], "fix-widget")
        self.assertEqual(head["branch_sync"], "↑2")
        self.assertEqual(head["branch_slot"], "diverged")
        self.assertEqual(head["branch_url"], "https://github.com/acme/widgets/tree/fix-widget")
        self.assertNotIn("project_url", head)
        self.assertEqual(head["forge"], "github")
        self.assertEqual(head["code_label"], "code .")

    def test_the_web_button_is_named_for_its_forge(self):
        name = self.beacon._forge_name
        self.assertEqual(name("https://github.com/acme/widgets"), "github")
        self.assertEqual(name("https://gitlab.example.io/acme/widgets"), "gitlab")
        self.assertEqual(name("https://bitbucket.org/acme/widgets"), "bitbucket")
        self.assertIsNone(name(""))

    def test_the_code_button_says_the_editor_it_runs(self):
        with mock.patch.object(self.beacon, "_button_cmd", return_value="/usr/local/bin/subl -n"):
            self.assertEqual(self.beacon._code_editor(), "subl")

    def test_an_untracked_branch_has_no_link(self):
        anchor = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, anchor, True)
        self.beacon.write_state("anchor.cwd", anchor)
        with mock.patch.object(self.beacon, "_detect_branch_info",
                               return_value=("fix-widget", "untracked", "", "feature")), \
             mock.patch.object(self.beacon, "_git_remote_url_normalized",
                               return_value="https://github.com/acme/widgets"):
            head = self.beacon._status_panel_head()
        self.assertEqual(head["branch"], "fix-widget")
        self.assertIsNone(head["branch_url"])


class GroupPage(BeaconTest):
    """STATUS-08: outside a repository the web button opens the group the
    clones below belong to, read from their origins, as `git web` does."""

    def setUp(self):
        super().setUp()
        self.root = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.root, True)

    def _clone(self, rel, origin):
        git = self.root / rel / ".git"
        git.mkdir(parents=True)
        (git / "config").write_text(
            '[core]\n\tbare = false\n[remote "origin"]\n'
            f'\turl = {origin}\n\tfetch = +refs/heads/*:refs/remotes/origin/*\n')

    def test_every_remote_form_maps_to_its_page(self):
        page = self.beacon._web_url_for_remote
        self.assertEqual(page("git@gitlab.com:acme/widgets.git"), "https://gitlab.com/acme/widgets")
        self.assertEqual(page("ssh://git@gitlab.com:2222/acme/widgets.git"),
                         "https://gitlab.com/acme/widgets")
        self.assertEqual(page("https://u@git.corp:8443/acme/widgets/"),
                         "https://git.corp:8443/acme/widgets")
        self.assertEqual(page("/srv/git/widgets.git"), "")

    def test_the_clones_name_their_group(self):
        # A child that isn't a clone counts through the first clone inside it,
        # so a subgroup's project names the same group.
        self._clone("g/a", "git@gitlab.com:acme/tools/a.git")
        self._clone("g/b", "https://gitlab.com/acme/tools/b.git")
        self._clone("g/sub/c", "git@gitlab.com:acme/tools/sub/c.git")
        url, _ = self.beacon._group_url_at(self.root / "g")
        self.assertEqual(url, "https://gitlab.com/acme/tools")

    def test_the_directory_name_breaks_a_tie(self):
        self._clone("tools/a", "git@gitlab.com:acme/tools/a.git")
        self._clone("tools/b", "git@github.com:someone/b.git")
        url, _ = self.beacon._group_url_at(self.root / "tools")
        self.assertEqual(url, "https://gitlab.com/acme/tools")

    def test_disagreeing_clones_name_no_group(self):
        self._clone("mix/a", "git@github.com:one/a.git")
        self._clone("mix/b", "git@github.com:two/b.git")
        url, ranked = self.beacon._group_url_at(self.root / "mix")
        self.assertEqual(url, "")
        self.assertEqual([u for u, _ in ranked], ["https://github.com/one", "https://github.com/two"])

    def test_a_directory_of_groups_names_its_forge(self):
        # Each child is a group holding clones, so the directory stands for the
        # forge itself; a stray clone filed beside them doesn't outvote it.
        self._clone("forge/tools/a", "git@gitlab.com:tools/a.git")
        self._clone("forge/web/b", "git@gitlab.com:web/b.git")
        self._clone("forge/stray", "git@gitlab.com:someone/stray.git")
        url, ranked = self.beacon._group_url_at(self.root / "forge")
        self.assertEqual(url, "https://gitlab.com")
        self.assertEqual(ranked[0], ("https://gitlab.com", 2))

    def test_a_directory_of_forges_names_each_and_chooses_none(self):
        self._clone("src/github/acme/a", "git@github.com:acme/a.git")
        self._clone("src/gitlab/tools/b", "git@gitlab.com:tools/b.git")
        url, ranked = self.beacon._group_url_at(self.root / "src")
        self.assertEqual(url, "")
        self.assertEqual([u for u, _ in ranked], ["https://github.com", "https://gitlab.com"])

    def test_most_of_the_clones_carry_the_group(self):
        for name in ("a", "b", "c"):
            self._clone(f"mostly/{name}", f"git@github.com:acme/{name}.git")
        self._clone("mostly/d", "git@github.com:someone/d.git")
        url, _ = self.beacon._group_url_at(self.root / "mostly")
        self.assertEqual(url, "https://github.com/acme")

    def _open_url(self, target, choose=None):
        opened = []
        with mock.patch.object(self.beacon, "_button_cmd", return_value=""), \
             mock.patch.object(self.beacon, "_git_remote_url_normalized", return_value=""), \
             mock.patch.object(self.beacon.subprocess, "run",
                               side_effect=lambda a, **k: opened.append(a) or types.SimpleNamespace(
                                   returncode=0, stderr=b"")), \
             contextlib.redirect_stdout(io.StringIO()):
            self.beacon.cmd_open_url(self.beacon.argparse.Namespace(dir=str(target), choose=choose))
        return opened

    def test_the_button_opens_the_group(self):
        self._clone("g/a", "git@gitlab.com:acme/tools/a.git")
        self.assertEqual(self._open_url(self.root / "g"), [["open", "https://gitlab.com/acme/tools"]])

    def test_the_button_lists_the_groups_it_could_not_choose_between(self):
        # The pages on stdout, for the status panel to ask which; the reason on
        # stderr, for a shell.
        self._clone("mix/a", "git@github.com:one/a.git")
        self._clone("mix/b", "git@github.com:two/b.git")
        out, err = io.StringIO(), io.StringIO()
        with self.assertRaises(SystemExit) as ctx, contextlib.redirect_stderr(err), \
                mock.patch.object(self.beacon, "_button_cmd", return_value=""), \
                mock.patch.object(self.beacon, "_git_remote_url_normalized", return_value=""), \
                contextlib.redirect_stdout(out):
            self.beacon.cmd_open_url(self.beacon.argparse.Namespace(dir=str(self.root / "mix"), choose=None))
        self.assertEqual(ctx.exception.code, self.beacon.OPEN_URL_CHOOSE)
        self.assertEqual(out.getvalue().split(), ["https://github.com/one", "https://github.com/two"])
        self.assertIn("https://github.com/one (1)", err.getvalue())

    def test_a_chosen_page_opens_only_if_the_clones_name_it(self):
        self._clone("mix/a", "git@github.com:one/a.git")
        self._clone("mix/b", "git@github.com:two/b.git")
        self.assertEqual(self._open_url(self.root / "mix", choose="https://github.com/two"),
                         [["open", "https://github.com/two"]])
        with self.assertRaises(SystemExit):
            self._open_url(self.root / "mix", choose="https://evil.example")

    def test_the_head_offers_the_button_for_a_group(self):
        self.beacon.write_state("anchor.cwd", str(self.root))
        self.beacon.write_state("anchor.group_url", "https://gitlab.com/acme/tools")
        with mock.patch.object(self.beacon, "_detect_branch_info", return_value=("", "", "", "")), \
             mock.patch.object(self.beacon, "_git_remote_url_normalized", return_value=""):
            head = self.beacon._status_panel_head()
        self.assertEqual(head["forge"], "gitlab")

    def test_the_head_offers_the_button_when_it_must_ask(self):
        self.beacon.write_state("anchor.cwd", str(self.root))
        self.beacon.write_state("anchor.group_choices", "https://github.com\nhttps://gitlab.com")
        with mock.patch.object(self.beacon, "_detect_branch_info", return_value=("", "", "", "")), \
             mock.patch.object(self.beacon, "_git_remote_url_normalized", return_value=""):
            head = self.beacon._status_panel_head()
        self.assertEqual(head["forge"], "github")


class ProfileBindsNoKeys(unittest.TestCase):
    """FOCUS-07 (retired): the beacon profile carries no Keyboard Map, so a
    beacon pane keeps the parent profile's own key bindings, and a profile an
    earlier install wrote with the ⌘⌥ switcher keys loses them on rewrite."""

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.home = Path(tmp.name)
        self.beacon = _load_beacon(self.home / "data")
        _no_iterm_prefs(self, self.beacon)

    def test_a_rewrite_drops_the_switcher_keys(self):
        profiles = self.home / "DynamicProfiles"
        profiles.mkdir()
        stale = profiles / "beacon.json"
        stale.write_text(json.dumps({"Profiles": [{"Name": "beacon", "Keyboard Map": {
            "0x5d-0x180000-0x1e-0x1": {"Action": 35, "Text": 'err=$("python3" "/old/scripts/beacon" switch --next)'}}}]}))
        with mock.patch.object(self.beacon, "_iterm_profiles_dir", return_value=profiles):
            ok, _ = self.beacon.install_dynamic_profile()
        self.assertTrue(ok)
        written = json.loads(stale.read_text())["Profiles"][0]
        self.assertNotIn("Keyboard Map", written)


class FocusByHash(BeaconTest):
    """FOCUS-05: `beacon focus <hash>` raises a session the way serve's
    `POST /focus` does, and fails with the reason when it can't."""

    def _focus(self, sh):
        err = io.StringIO()
        with contextlib.redirect_stderr(err):
            self.beacon.cmd_focus(types.SimpleNamespace(hash=sh))
        return err.getvalue()

    def test_a_focused_session_exits_zero(self):
        with mock.patch.object(self.beacon, "_focus_session", return_value=(True, "focused")) as f:
            self.assertEqual(self._focus("abcdef01"), "")
        f.assert_called_once_with("abcdef01")

    def test_a_refusal_exits_non_zero_with_the_reason(self):
        with mock.patch.object(self.beacon, "_focus_session", return_value=(False, "not focusable")):
            with self.assertRaises(SystemExit) as cm:
                self._focus("abcdef01")
        self.assertEqual(cm.exception.code, 1)


class AReviewBlockHoldsTheSession(BeaconTest):
    """CMD-33: `beacon block <target>` holds the session blocked on a review its
    caller opened outside Claude Code, until `beacon unblock`. The tab leads with
    `👀` and takes the blocked fill (TITLE-06, BADGE-09a), the status line names
    the target (STATUS-04), and no hook releases it."""

    TARGET = "/work/acme-widget/CHANGELOG.md"

    def setUp(self):
        super().setUp()
        patcher = mock.patch.object(self.beacon, "render")
        self.render = patcher.start()
        self.addCleanup(patcher.stop)

    def _block(self, *target, skill=None):
        self.beacon.cmd_block(types.SimpleNamespace(target=list(target or [self.TARGET]), skill=skill))

    def _unblock(self):
        self.beacon.cmd_unblock(types.SimpleNamespace())

    def _hook(self, event, **payload):
        with mock.patch.object(sys, "stdin", io.StringIO(json.dumps(payload))):
            self.beacon.cmd_hook(mock.Mock(event=event, kind=""))

    def _statusline(self):
        buf = io.StringIO()
        with mock.patch.object(self.beacon.sys, "stdin", io.StringIO("{}")), \
             contextlib.redirect_stdout(buf):
            sys.stdout.write("".join(line + "\n" for line in self.beacon._status_lines()))
        return buf.getvalue()

    def test_block_records_the_target_and_skill(self):
        self._block(skill="anchor:release")
        state = self.beacon.resolve()
        self.assertEqual(state["kind"], "review")
        self.assertEqual(state["review"]["target"], self.TARGET)
        self.assertEqual(state["review"]["skill"], "anchor:release")
        self.render.assert_called()

    def test_the_tab_leads_with_eyes_and_takes_the_blocked_fill(self):
        self._block()
        state = {**self.beacon.resolve(), "activity": "background"}
        self.assertEqual(self.beacon._mode_glyph_for(state),
                         self.beacon.BLOCKED_TITLE_LEADS["review"])
        self.assertEqual(self.beacon._color_state_for(state), "blocked")

    def test_the_status_panel_draws_the_review_as_its_own_row(self):
        self._block("https://example.com/acme/pull/7")
        payload = self.beacon._status_panel_payload()
        self.assertEqual(payload["review"]["glyph"], "👀")
        self.assertEqual(payload["review"]["target"], "https://example.com/acme/pull/7")
        self.assertEqual(payload["review"]["href"], "https://example.com/acme/pull/7")
        # The row carries the target, so the line STATUS-04 puts in the others' place isn't drawn twice.
        self.assertEqual(payload["lines"], [])

    def test_a_path_target_is_not_linked(self):
        self._block()
        review = self.beacon._status_panel_payload()["review"]
        self.assertEqual(review["target"], self.TARGET)
        self.assertIsNone(review["href"])

    def test_the_eyes_lead_ahead_of_a_declared_mode(self):
        self.beacon.write_mode("release", "")
        self._block()
        self.assertEqual(self.beacon._mode_glyph_for(self.beacon.resolve()),
                         self.beacon.BLOCKED_TITLE_LEADS["review"])

    SHELL = {"id": "b1", "type": "shell", "status": "running", "command": "review-diff.sh"}

    def test_no_hook_releases_it_while_work_runs(self):
        self._block()
        for event in ("PreToolUse", "PostToolUse", "Stop", "UserPromptSubmit"):
            with self.subTest(event=event):
                self._hook(event, tool_name="Bash", tool_input={"command": "true"},
                           prompt="ok", background_tasks=[self.SHELL])
                self.assertEqual(self.beacon.resolve()["kind"], "review")

    def test_a_turn_ending_with_nothing_running_releases_it(self):
        # Nothing is left running to show the review, so none is open: this is
        # what clears a review requested and then never launched.
        self._block()
        self._hook("Stop", background_tasks=[])
        self.assertIsNone(self.beacon.read_review_block())

    def test_unblock_releases_it_and_is_safe_to_repeat(self):
        self._block()
        self._unblock()
        self._unblock()
        state = self.beacon.resolve()
        self.assertIsNone(state["kind"])
        self.assertIsNone(state["review"])

    def test_an_open_prompt_names_its_own_kind(self):
        self._block()
        self._hook("PermissionRequest", tool_name="AskUserQuestion", tool_input={})
        self.assertEqual(self.beacon.resolve()["kind"], "question")

    def test_a_fresh_start_and_a_disengage_drop_it(self):
        for drop in (self.beacon._wipe_session_for_fresh_start, self.beacon._disengage):
            with self.subTest(drop=drop.__name__):
                self._block()
                drop()
                self.assertIsNone(self.beacon.read_review_block())

    def test_the_status_line_returns_when_it_ends(self):
        self.beacon.write_mode("pause", "back after standup")
        self._block()
        self._unblock()
        self.assertIn("back after standup", self._statusline())

    def test_the_fleet_record_carries_it(self):
        self.beacon.write_state("anchor.project", "acme/widget")
        self.beacon.write_state("anchor.cwd", str(self.data_dir))
        self._block(skill="anchor:commit")
        record = self.beacon._resolve_session(self.beacon.session_hash())
        self.assertEqual(record["kind"], "review")
        self.assertEqual(record["color_state"], "blocked")
        self.assertEqual(record["review"], {"target": self.TARGET, "skill": "anchor:commit"})

    def test_a_malformed_record_is_logged_and_reads_as_none(self):
        self.beacon.write_state("review", "{not json")
        self.assertIsNone(self.beacon.read_review_block())
        self.assertIn("state.review", [r["op"] for r in self.beacon.read_error_log()])


class AnchorAnnouncesItsReviews(BeaconTest):
    """HOOK-17: anchor announces `attention.requested` from a foreground step
    before its review opens, and `attention.released` with the verdict. The
    request holds a review (CMD-33); the release, read from whichever tool the
    agent read the verdict with, drops it."""

    TARGET = "https://x.test/acme/widget/pull/7"

    def _post(self, tool, response):
        payload = {"tool_name": tool, "tool_input": {}, "tool_response": response}
        with mock.patch.object(sys, "stdin", io.StringIO(json.dumps(payload))):
            self.beacon.cmd_hook(mock.Mock(event="PostToolUse", kind=""))

    def _request(self, **body):
        body = body or {"target": self.TARGET, "skill": "prepare-review"}
        self._post("Bash", {"stdout": "REVIEW_MODE=diff\n"
                            f"codes.bridgeai.anchor/attention.requested {json.dumps(body)}\n"})

    def test_a_request_holds_the_review(self):
        self._request()
        review = self.beacon.read_review_block()
        self.assertEqual(review["target"], self.TARGET)
        self.assertEqual(review["skill"], "prepare-review")
        self.assertEqual(self.beacon.resolve()["kind"], "review")

    def test_a_request_with_no_target_holds_nothing(self):
        self._request(skill="commit")
        self.assertIsNone(self.beacon.read_review_block())

    def test_a_release_in_bash_output_drops_it(self):
        self._request()
        self._post("Bash", {"stdout": "codes.bridgeai.anchor/attention.released {}\n"
                            "REVIEW_VERDICT=approved\n"})
        self.assertIsNone(self.beacon.read_review_block())

    def test_a_release_read_with_another_tool_drops_it(self):
        self._request()
        self._post("Read", {"type": "text", "file": {
            "filePath": "/tmp/tasks/b1.output",
            "content": "codes.bridgeai.anchor/attention.released {}\nREVIEW_VERDICT=approved\n"}})
        self.assertIsNone(self.beacon.read_review_block())

    def test_a_request_read_from_a_file_holds_nothing(self):
        self._post("Read", {"type": "text", "file": {
            "filePath": "/work/anchor/guides/x.md",
            "content": f"codes.bridgeai.anchor/attention.requested {json.dumps({'target': self.TARGET})}\n"}})
        self.assertIsNone(self.beacon.read_review_block())

    def _notified(self, output: str | None) -> Path:
        """A prompt that wakes the agent for a finished background review whose
        output it never reads. None leaves the named file missing."""
        path = self.data_dir / "tasks" / "b1.output"
        if output is not None:
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(output)
        prompt = ("<task-notification>\n<task-id>b1</task-id>\n"
                  f"<output-file>{path}</output-file>\n<status>completed</status>\n"
                  "</task-notification>")
        with mock.patch.object(sys, "stdin", io.StringIO(json.dumps({"prompt": prompt}))):
            self.beacon.cmd_hook(mock.Mock(event="UserPromptSubmit", kind=""))
        return path

    def test_a_finished_tasks_output_file_releases_the_review(self):
        self._request()
        self._notified("x" * (2 * self.beacon._RELEASE_SCAN_BYTES)
                       + "\nREVIEW_VERDICT=approved\n"
                       "codes.bridgeai.anchor/attention.released {}\n\n[exited with code 0]\n")
        self.assertIsNone(self.beacon.read_review_block())

    def test_an_output_file_without_the_release_keeps_the_review(self):
        self._request()
        self._notified("REVIEW_MODE=diff\nstill open\n")
        self.assertEqual(self.beacon.read_review_block()["target"], self.TARGET)

    def test_a_missing_output_file_is_logged_and_keeps_the_review(self):
        self._request()
        self._notified(None)
        self.assertEqual(self.beacon.read_review_block()["target"], self.TARGET)
        self.assertEqual(self.beacon.read_error_log()[-1]["op"], "review.output-file")

    @unittest.skipUnless(hasattr(os, "mkfifo"), "needs a FIFO")
    def test_an_output_file_that_is_a_fifo_is_skipped_without_blocking(self):
        # The path comes from prompt text; opening a FIFO with no writer would
        # hold the prompt hook open.
        self._request()
        fifo = self.data_dir / "tasks" / "b1.output"
        fifo.parent.mkdir(parents=True, exist_ok=True)
        os.mkfifo(fifo)
        self._notified(None)
        self.assertEqual(self.beacon.read_review_block()["target"], self.TARGET)
        self.assertEqual(self.beacon.read_error_log()[-1]["op"], "review.output-file")

    def test_the_subscription_is_declared(self):
        manifest = (REPO_ROOT / "plugin.yml").read_text()
        for key in ("attention.requested", "attention.released"):
            self.assertIn(f"codes.bridgeai.anchor/{key}", manifest)


class PermissionRequestPaintsBlockedImmediately(BeaconTest):
    """HOOK-03e: the Notification that reports the same block arrives on a
    six-second timer, and PreToolUse has written `working` by then — so the tab
    reads busy through the window the session is actually blocked. This hook
    fires in-band with the ask."""

    def _ask(self, tool_name="ExitPlanMode"):
        args = mock.Mock(event="PermissionRequest", kind="")
        payload = json.dumps({"tool_name": tool_name, "tool_input": {}})
        with mock.patch.object(sys, "stdin", io.StringIO(payload)):
            self.beacon.cmd_hook(args)

    def test_it_blocks_in_every_mode(self):
        # Unlike an idle prompt (HOOK-03d), a permission request reports
        # something the user does not already know, parked session or not.
        for mode in ("dev", "pause", "done", "release", "retro"):
            with self.subTest(mode=mode):
                self.beacon.remove_state("activity")
                self.beacon.remove_state("pending-attention")
                self.beacon.write_mode(mode, "")
                self._ask()
                self.assertEqual(self.beacon.read_activity(), "blocked")
                self.assertEqual(self.beacon.read_state("pending-attention"), "question")

    def test_it_overrides_the_working_write_pretooluse_just_made(self):
        with mock.patch.object(sys, "stdin", io.StringIO("{}")):
            self.beacon.cmd_hook(mock.Mock(event="PreToolUse", kind=""))
        self.assertEqual(self.beacon.read_activity(), "working")
        self._ask()
        self.assertEqual(
            self.beacon.read_state("pending-attention"), "question",
            "PreToolUse clears the marker on its way past; the ask re-sets it",
        )
        self.assertEqual(
            self.beacon._color_state_for(
                {"activity": self.beacon.read_activity(), "pending_attention": True}),
            "blocked",
        )

    def test_the_hook_is_wired_unmatched(self):
        # A matcher here would scope the hook to a tool name, and the block is
        # the same whichever tool raised it.
        wiring = json.loads(
            (REPO_ROOT / "hooks" / "hooks.json").read_text(encoding="utf-8"))
        entries = wiring["hooks"]["PermissionRequest"]
        self.assertEqual(len(entries), 1)
        self.assertNotIn("matcher", entries[0])
        for h in entries[0]["hooks"]:
            self.assertIn("hook PermissionRequest", h["command"])


class StoodDownIsDeclaredByTheMode(unittest.TestCase):
    """STATE-15: the halted/active split is an attribute on MODE_SPECS, not a
    tuple of names at a call site — a mode added later answers for itself. This
    also pins the partition itself, which two behaviors depend on."""

    def setUp(self):
        self.beacon = _load_beacon(REPO_ROOT / "tests")

    def test_the_partition(self):
        halted = {m for m, s in self.beacon.MODE_SPECS.items() if s.get("stood_down")}
        self.assertEqual(halted, {"pause", "done"})

    def test_every_mode_declares_a_boolean_or_omits_it(self):
        for mode, spec in self.beacon.MODE_SPECS.items():
            with self.subTest(mode=mode):
                self.assertIsInstance(spec.get("stood_down", False), bool)

    def test_the_dropped_kind_is_the_only_one_hook_03d_names(self):
        # HOOK-03d exempts exactly one kind, and it is the one that reports
        # what the user did themselves. Every other attention kind is news.
        self.assertIn(self.beacon.IDLE_NOTIFICATION,
                      self.beacon.ATTENTION_NOTIFICATIONS)
        self.assertEqual(self.beacon.IDLE_NOTIFICATION, "idle_prompt")


class PauseWritesOnlyTheMode(BeaconTest):
    """Entering a mode writes the mode and nothing else.

    Pause used to also snapshot the resolved project and task into overrides so
    the identity held still while parked, and auto-resume then *preserved* them —
    so one pause pinned a session's identity permanently, above every provider.
    Live state showed the result: tasks pinned to branches the session had long
    left, and project labels a version and a half stale. The sessions view reads the
    last-rendered snapshot for the same stability, and a snapshot cannot outrank a
    live provider."""

    def test_pause_pins_no_identity(self):
        self.beacon.write_state("resolved", json.dumps({
            "project": "shown-proj", "project_provider": "git-remote",
            "task": "shown-task", "task_provider": "branch",
        }))
        self.beacon.cmd_pause(mock.Mock(note=["waiting", "for", "VPN"], clear_screen=False))
        self.assertEqual(self.beacon.read_mode(), ("pause", "waiting for VPN"))
        self.assertIsNone(self.beacon.read_state("override.project"))
        self.assertIsNone(self.beacon.read_state("override.task"))

    def test_pause_never_reresolves(self):
        # The freeze read the cached snapshot precisely to keep the task chain's
        # gh/glab PR-title provider out of this hot, user-facing path. Writing
        # nothing but the mode keeps that property for free.
        with mock.patch.object(self.beacon, "resolve",
                               side_effect=AssertionError("pause must not re-resolve")):
            self.beacon.write_mode("pause", "")
        self.assertEqual(self.beacon.read_mode()[0], "pause")

    def test_leaving_the_mode_restores_the_resolved_task(self):
        # The pin outranked every provider (OVR-02), so what it froze is what the
        # session showed forever. With nothing pinned, the chain answers again.
        self.beacon.write_state("override.task", "a real label")
        self.beacon.cmd_pause(mock.Mock(note=[], clear_screen=False))
        self.beacon.cmd_resume(mock.Mock())
        self.assertEqual(self.beacon.read_mode()[0], "dev")
        self.assertIsNone(self.beacon.read_state("override.task"),
                          "resume drops the overrides it always did")


class EngagementMarker(BeaconTest):
    """BADGE-14: any apply() call places the per-pane engagement marker.
    `beacon clear` (no field) removes it and disengages the pane."""

    def test_apply_places_marker(self):
        marker = self.beacon._engagement_marker_path()
        self.assertIsNotNone(marker)
        self.assertFalse(marker.exists(), "marker should be absent pre-engagement")

        self.beacon.apply({**_base_state(), "activity": "idle"})

        self.assertTrue(marker.exists(), "apply() must place the engagement marker")

    def test_clear_no_field_disengages(self):
        # Engage first
        self.beacon.apply({**_base_state(), "activity": "working"})
        marker = self.beacon._engagement_marker_path()
        self.assertTrue(marker.exists())
        self.cli_calls.clear()

        self.beacon.cmd_clear(mock.Mock(field=None))

        self.assertFalse(marker.exists(), "clear (no field) must remove the engagement marker")
        self.assertIn(("clear",), self.cli_calls,
                      "clear (no field) must reset badge + tab color to default")
        self.assertIn(("uservar", "beacon_project", ""), self.cli_calls,
                      "clear (no field) must empty the badge text")
        self.assertIn(("uservar", "beacon_task", ""), self.cli_calls,
                      "clear (no field) must empty the task slot so a stale "
                      "task doesn't linger on the badge after disengagement")

    def test_clear_with_field_keeps_engagement(self):
        self.beacon.apply({**_base_state(), "activity": "working"})
        marker = self.beacon._engagement_marker_path()
        self.assertTrue(marker.exists())

        self.beacon.cmd_clear(mock.Mock(field="project"))

        self.assertTrue(
            marker.exists(),
            "per-field clear must NOT disengage — engagement persists across overrides",
        )


class ResolveUrlForgeFallback(BeaconTest):
    """When tack has no link for the current branch but a forge knows of an
    MR/PR for that branch, resolve_url prefers the forge URL over the branch
    tree fallback. Without this step the chip never lands on an MR/Issue when
    the user hasn't populated tack manually."""

    def _patch_chain(self, branch: str, remote_url: str, fake_run, which=None):
        """Common patches: no override, no tack, fixed branch + remote, all
        subprocess calls routed through fake_run. `which` defaults to "gh and
        glab present"; pass `lambda _: False` to simulate neither installed."""
        if which is None:
            which = lambda x: f"/usr/local/bin/{x}" if x in ("gh", "glab") else None
        return [
            mock.patch.object(self.beacon, "p_override", return_value=""),
            mock.patch.object(self.beacon, "_tack_url_for", return_value=("", "")),
            mock.patch.object(self.beacon, "p_branch", return_value=branch),
            mock.patch.object(self.beacon, "_git_remote_url_normalized",
                              return_value=remote_url),
            mock.patch.object(self.beacon, "_which", side_effect=which),
            mock.patch("subprocess.run", side_effect=fake_run),
        ]

    def test_returns_gh_pr_url_when_tack_empty_and_pr_exists(self):
        pr_url = "https://github.com/chris-peterson/beacon/pull/42"
        gh_out = f'[{{"url":"{pr_url}","number":42,"title":"chip best url"}}]\n'

        def fake_run(cmd, *args, **kwargs):
            if cmd[:2] == ["gh", "pr"]:
                return subprocess.CompletedProcess(cmd, 0, stdout=gh_out, stderr="")
            return subprocess.CompletedProcess(cmd, 1, stdout="", stderr="")

        patches = self._patch_chain(
            "chip-best-url", "https://github.com/chris-peterson/beacon", fake_run,
        )
        for p in patches: p.start()
        try:
            url, _ = self.beacon.resolve_url(Path("/tmp/fake"))
        finally:
            for p in patches: p.stop()

        self.assertEqual(url, pr_url)

    def test_returns_glab_mr_url_on_gitlab_remote(self):
        mr_url = "https://gitlab.example.com/team/repo/-/merge_requests/17"
        glab_out = f'[{{"web_url":"{mr_url}","iid":17,"title":"some MR"}}]\n'

        def fake_run(cmd, *args, **kwargs):
            if cmd[:2] == ["glab", "mr"]:
                return subprocess.CompletedProcess(cmd, 0, stdout=glab_out, stderr="")
            return subprocess.CompletedProcess(cmd, 1, stdout="", stderr="")

        patches = self._patch_chain(
            "feature-x", "https://gitlab.example.com/team/repo", fake_run,
        )
        for p in patches: p.start()
        try:
            url, _ = self.beacon.resolve_url(Path("/tmp/fake"))
        finally:
            for p in patches: p.stop()

        self.assertEqual(url, mr_url)

    def test_falls_through_to_branch_url_when_forge_tool_missing(self):
        def fake_run(cmd, *args, **kwargs):
            return subprocess.CompletedProcess(cmd, 0, stdout="[]", stderr="")

        patches = self._patch_chain(
            "chip-best-url", "https://github.com/chris-peterson/beacon",
            fake_run, which=lambda _: False,
        )
        for p in patches: p.start()
        try:
            url, _ = self.beacon.resolve_url(Path("/tmp/fake"))
        finally:
            for p in patches: p.stop()

        self.assertEqual(url, "https://github.com/chris-peterson/beacon/tree/chip-best-url")


class TackUrlComesFromTheAnnouncedRoute(BeaconTest):
    """PROV-07's tack tier reads the route tack announced for this session, and
    asks tack's CLI what that route currently holds.

    Which route was a guess before: the session id scanned out of every route
    file, then a `.tack` pin, then the branch, then the project name. tack names
    it now, so there is nothing to correlate — and nothing to ask when it has
    named none, which is what keeps the dependency optional.
    """

    ISSUE = "https://gl.test/acme/widgets/-/issues/2"

    def _tack_url(self, doc, *, route="widget-cache-maintenance"):
        def fake_run(cmd, *a, **k):
            if cmd[:2] == ["tack", "tree"]:
                self.assertEqual(cmd[2], route, "asks for the announced route")
                return subprocess.CompletedProcess(
                    cmd, 0, stdout=json.dumps(doc), stderr="")
            return subprocess.CompletedProcess(cmd, 1, stdout="", stderr="")
        if route:
            self.beacon.write_state("announced.route", json.dumps({"route": route}))
        patches = [
            mock.patch.object(self.beacon, "_which",
                              side_effect=lambda x: "/bin/tack" if x == "tack" else None),
            mock.patch.dict(self.beacon._ROUTE_DOCS, {}, clear=True),
            mock.patch("subprocess.run", side_effect=fake_run),
        ]
        for p in patches: p.start()
        try:
            return self.beacon._tack_url_for()
        finally:
            for p in patches: p.stop()

    def test_the_announced_route_supplies_the_deliverable(self):
        # The slug differs from any branch or project name, which is exactly the
        # case the old correlation could not reach.
        doc = {"slug": "widget-cache-maintenance",
               "tacks": [{"status": "in_progress",
                          "deliverable": {"label": "widgets#2", "url": self.ISSUE}}]}
        self.assertEqual(self._tack_url(doc)[0], self.ISSUE)

    def test_the_chain_prefers_in_progress_over_done(self):
        doc = {"slug": "widget-cache-maintenance", "tacks": [
            {"status": "done", "done_at": "2026-07-01",
             "deliverable": {"url": "https://x/old"}},
            {"status": "in_progress", "deliverable": {"url": self.ISSUE}},
        ]}
        self.assertEqual(self._tack_url(doc)[0], self.ISSUE)

    def test_it_falls_through_to_the_newest_completed_deliverable(self):
        doc = {"slug": "widget-cache-maintenance", "tacks": [
            {"status": "done", "done_at": "2026-07-01",
             "deliverable": {"url": "https://x/old"}},
            {"status": "done", "done_at": "2026-08-01",
             "deliverable": {"url": self.ISSUE}},
        ]}
        self.assertEqual(self._tack_url(doc)[0], self.ISSUE)

    def test_a_route_the_cli_cannot_serve_yields_nothing(self):
        # Renamed, removed, or a tack version that does not know the route.
        self.assertEqual(self._tack_url({"tacks": []}), ("", ""))

    def test_no_announced_route_asks_tack_nothing(self):
        # The dependency is optional and costs nothing when absent: with no
        # binding there is no slug, so no subprocess runs.
        with mock.patch.dict(self.beacon._ROUTE_DOCS, {}, clear=True), \
             mock.patch("subprocess.run",
                        side_effect=AssertionError("tack invoked")):
            self.assertEqual(self.beacon._tack_url_for(), ("", ""))

    def test_the_route_is_asked_for_once_per_process(self):
        calls = []

        def fake_run(cmd, *a, **k):
            calls.append(cmd)
            return subprocess.CompletedProcess(
                cmd, 0, stdout=json.dumps({"slug": "r", "tacks": []}), stderr="")

        self.beacon.write_state("announced.route", json.dumps({"route": "r"}))
        with mock.patch.object(self.beacon, "_which", return_value="/bin/tack"), \
             mock.patch.dict(self.beacon._ROUTE_DOCS, {}, clear=True), \
             mock.patch("subprocess.run", side_effect=fake_run):
            self.beacon._tack_url_for()
            self.beacon._tack_route_urls()
            self.beacon._tack_landed_urls()
        self.assertEqual(len(calls), 1, "one route, one subprocess")


class CacheKeyIsPaneStable(BeaconTest):
    """The handoff cache files (cwd / url) and the engagement marker key on the
    pane GUID, not the full ITERM_SESSION_ID: the `wNtNpN` positional prefix
    changes when a pane is moved between windows/tabs/splits, and keying on it
    left the `↗ code` button reading a file written under the pane's old
    position, so it silently no-op'd."""

    def _key(self, iterm_id):
        with mock.patch.dict(os.environ, {"ITERM_SESSION_ID": iterm_id}):
            return self.beacon._iterm_cache_key()

    def test_strips_positional_prefix_to_guid(self):
        self.assertEqual(self._key("w2t0p1:AB30E8DC-1234"), "AB30E8DC-1234")

    def test_key_is_invariant_across_pane_moves(self):
        self.assertEqual(self._key("w2t0p1:GUID-X"), self._key("w1t0p0:GUID-X"))

    def test_synthesized_non_iterm_id_survives(self):
        self.assertEqual(self._key("claude-session:uuid-9"), "uuid-9")

    def test_no_pane_id_yields_none(self):
        with mock.patch.dict(os.environ, {}, clear=False):
            os.environ.pop("ITERM_SESSION_ID", None)
            self.assertIsNone(self.beacon._iterm_cache_key())

    def test_engagement_marker_found_after_pane_move(self):
        with mock.patch.dict(os.environ, {"ITERM_SESSION_ID": "w2t0p1:GUID-Z"}):
            self.beacon.place_engagement_marker()
        # Pane moved: same GUID, new positional prefix.
        with mock.patch.dict(os.environ, {"ITERM_SESSION_ID": "w0t3p2:GUID-Z"}):
            self.assertTrue(
                self.beacon._engagement_marker_path().exists(),
                "engagement marker must survive a pane move (keyed on GUID)")


class SessionSeedIsPaneStable(BeaconTest):
    """The session seed (and thus the state-bucket hash) keys on the pane GUID,
    not the full ITERM_SESSION_ID: iTerm2 rewrites the `wNtNpN` positional
    prefix when a pane is moved, so seeding on the full id fragmented a pane's
    state into a fresh bucket on every move. The synthesized `claude-session:`
    form is kept whole so a bare `beacon set` and the hooks converge on it."""

    def test_seed_strips_positional_prefix(self):
        with mock.patch.dict(os.environ, {"ITERM_SESSION_ID": "w2t0p1:GUID-A"}):
            self.assertEqual(self.beacon._session_seed(), "GUID-A")

    def test_seed_is_invariant_across_pane_moves(self):
        with mock.patch.dict(os.environ, {"ITERM_SESSION_ID": "w2t0p1:GUID-A"}):
            moved_a = self.beacon.session_hash()
        with mock.patch.dict(os.environ, {"ITERM_SESSION_ID": "w1t3p0:GUID-A"}):
            moved_b = self.beacon.session_hash()
        self.assertEqual(moved_a, moved_b)

    def test_seed_keeps_synthesized_form_whole(self):
        with mock.patch.dict(os.environ, {"ITERM_SESSION_ID": "claude-session:xyz"}):
            self.assertEqual(self.beacon._session_seed(), "claude-session:xyz")


class BadgeFormatReferencesTaskSlot(BeaconTest):
    """BADGE-03: the badge text must reflect the resolved task value, not just
    the project. The format string is the contract between the plugin (writer
    of beacon_task) and iTerm2 (renderer of the slot)."""

    def test_badge_format_includes_beacon_task(self):
        self.assertIn(
            r"\(user.beacon_task)", self.beacon.BADGE_FORMAT,
            "BADGE_FORMAT must reference user.beacon_task so the slot lands "
            "on the badge",
        )

    def test_profile_template_badge_text_is_empty(self):
        # BADGE-15: the badge is opt-in and off by default, so the profile's
        # static "Badge Text" backstop is empty — the plugin/shell only emit
        # SetBadgeFormat when the user enables the badge in config.
        template = json.loads((REPO_ROOT / "iterm" / "profile.json.template").read_text(encoding="utf-8"))
        self.assertEqual(template["Profiles"][0]["Badge Text"], "")


class BadgeToggle(BeaconTest):
    """BADGE-15: the pane badge is opt-in and off by default. The render always
    paints the tab color (the primary state signal); it emits the badge OSCs
    only when the user config enables the badge."""

    def test_default_off_paints_tab_not_badge(self):
        with mock.patch.object(self.beacon, "_badge_enabled", return_value=False):
            self.beacon.apply({**_base_state(), "activity": "working"})
        kinds = [c[0] for c in self.cli_calls]
        self.assertIn("tab-color", kinds)
        self.assertNotIn("badge-color", kinds)
        self.assertNotIn("badge-format", kinds)

    def test_enabled_paints_badge(self):
        self.beacon.apply({**_base_state(), "activity": "working"})
        kinds = [c[0] for c in self.cli_calls]
        self.assertIn("badge-color", kinds)
        self.assertIn("badge-format", kinds)


class BadgeConfigToggle(unittest.TestCase):
    """BADGE-15: _badge_enabled reads the user config's `badge` key (default
    off). Loaded without BeaconTest's badge mock so the real gate runs."""

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.beacon = _load_beacon(Path(self._tmp.name))
        self.addCleanup(self._tmp.cleanup)

    def test_toggle_reads_config(self):
        for val in ("on", "true", "1", "yes", True):
            with mock.patch.object(self.beacon, "_load_config", return_value={"badge": val}):
                self.assertTrue(self.beacon._badge_enabled(), val)
        for cfg in ({}, {"badge": "off"}, {"badge": False}, {"badge": "no"}):
            with mock.patch.object(self.beacon, "_load_config", return_value=cfg):
                self.assertFalse(self.beacon._badge_enabled(), cfg)


class TwoLineTitle(BeaconTest):
    """TITLE-05: the tab / window-title Name carries the task on a second line
    via beacon_task_nl (newline-prefixed), while BADGE_FORMAT stays a single
    " · "-joined line."""

    def test_title_format_uses_task_nl(self):
        self.assertIn(r"\(user.beacon_task_nl)", self.beacon.TITLE_FORMAT)
        self.assertNotIn(r"\(user.beacon_task)", self.beacon.TITLE_FORMAT)

    def test_title_format_leads_with_prefix(self):
        # TITLE-06: the paused mode lead prefixes line 1, ahead of the project.
        self.assertIn(r"\(user.beacon_title_prefix)", self.beacon.TITLE_FORMAT)
        self.assertLess(
            self.beacon.TITLE_FORMAT.index(r"\(user.beacon_title_prefix)"),
            self.beacon.TITLE_FORMAT.index(r"\(user.beacon_project)"),
        )

    def test_apply_publishes_newline_prefixed_task(self):
        self.beacon.apply({**_base_state(), "task": "fix bug"})
        self.assertIn(("uservar", "beacon_task_nl", "\n  fix bug"), self.cli_calls)

    def test_empty_task_collapses(self):
        self.beacon.apply({**_base_state(), "task": ""})
        self.assertIn(("uservar", "beacon_task_nl", ""), self.cli_calls)


class MarkdownEmphasis(BeaconTest):
    """TITLE-05b / STATUS-01a: the emphasis a person writes into a task or a
    mode note becomes markup on the two surfaces that have any — HTML on the
    tab's line 2, SGR on the status line — and stays literal text everywhere
    else."""

    def test_bold_and_italic_become_tags(self):
        self.assertEqual(
            self.beacon._title_markup("pick this up with **anchor**, then *push*"),
            "pick this up with <b>anchor</b>, then <i>push</i>")

    def test_underscore_forms_need_word_boundaries(self):
        self.assertEqual(self.beacon._title_markup("__loud__ and _quiet_"),
                         "<b>loud</b> and <i>quiet</i>")
        for plain in ("rename beacon_task_nl", "_publish_links_ok", "2 * 3 * 4"):
            self.assertEqual(self.beacon._title_markup(plain), plain)

    def test_adjacent_runs_do_not_merge(self):
        self.assertEqual(self.beacon._title_markup("**a** then **b**"),
                         "<b>a</b> then <b>b</b>")

    def test_the_rest_of_the_line_is_escaped(self):
        self.assertEqual(self.beacon._title_markup("fix <3 handling & more"),
                         "fix &lt;3 handling &amp; more")

    def test_only_entities_iterm_decodes_are_escaped(self):
        self.assertEqual(self.beacon._title_markup("inactive for >30 min"),
                         "inactive for >30 min")

    def test_apply_publishes_the_marked_up_task(self):
        self.beacon.apply({**_base_state(), "task": "ship **it**"})
        self.assertIn(("uservar", "beacon_task_nl", "\n  ship <b>it</b>"),
                      self.cli_calls)

    def test_the_snapshot_keeps_the_source_text(self):
        self.beacon.apply({**_base_state(), "task": "ship **it**"})
        snapshot = json.loads(self.beacon.read_state("resolved"))
        self.assertEqual(snapshot["task_nl"], "ship **it**")


class ResolvedUrlPersistence(BeaconTest):
    """STATUS-02: _publish_links persists the resolved URL so the status line
    can render it without re-running resolve_url (git, and possibly gh/glab) on
    every prompt. The `url-<pane-guid>.txt` handoff file the `↖ web` button read
    is retired with the button — the persisted state is the single source."""

    def _publish(self, url, label, cwd="/x"):
        with mock.patch.object(self.beacon, "_detect_branch_info",
                               return_value=("main", "clean", "", "default")), \
             mock.patch.object(self.beacon, "_project_full_at", return_value="gh:acme/widget"), \
             mock.patch.object(self.beacon, "_iterm_cache_key", return_value="GUID"), \
             mock.patch.object(self.beacon, "resolve_url", return_value=(url, label)):
            self.beacon._publish_links(Path(cwd))

    def test_resolution_is_persisted(self):
        self._publish("https://gh.test/acme/widget/pull/7", "acme/widget#7")
        self.assertEqual(self.beacon.read_state("resolved.url"),
                         "https://gh.test/acme/widget/pull/7")
        self.assertEqual(self.beacon.read_state("resolved.url_label"), "acme/widget#7")

    def test_no_handoff_file_is_written(self):
        # The status-bar buttons that read them are gone (3.0).
        self._publish("https://gh.test/acme/widget/pull/7", "acme/widget#7")
        self.assertFalse((self.beacon.CACHE_DIR / "url-GUID.txt").exists())
        self.assertFalse((self.beacon.CACHE_DIR / "cwd-GUID.txt").exists())

    def test_url_only_change_still_republishes(self):
        # The URL rides the last-value gate's signature but not the uservar
        # payload. Two URLs can differ while every chip is identical, and the
        # persisted value must follow — otherwise the footer link goes stale.
        self._publish("https://gh.test/acme/widget/tree/a", "acme/widget")
        # Deliberately does NOT reset the gate — that is what's under test.
        with mock.patch.object(self.beacon, "_detect_branch_info",
                               return_value=("main", "clean", "", "default")), \
             mock.patch.object(self.beacon, "_project_full_at", return_value="gh:acme/widget"), \
             mock.patch.object(self.beacon, "_iterm_cache_key", return_value="GUID"), \
             mock.patch.object(self.beacon, "resolve_url",
                               return_value=("https://gh.test/acme/widget/tree/b", "acme/widget")):
            self.beacon._publish_links(Path("/x"))
        self.assertEqual(self.beacon.read_state("resolved.url"),
                         "https://gh.test/acme/widget/tree/b")


class DeliverableAccumulation(BeaconTest):
    """STATUS-03: _publish_links records each deliverable the URL resolver
    lands on, so the status line can show what the session has crossed. Only
    forge issue/PR/MR URLs count — a branch or repo page is not a deliverable."""

    def _publish(self, url, project_full="gh:acme/widgets", route=()):
        with mock.patch.object(self.beacon, "_detect_branch_info",
                               return_value=("main", "clean", "", "default")), \
             mock.patch.object(self.beacon, "_project_full_at", return_value=project_full), \
             mock.patch.object(self.beacon, "_iterm_cache_key", return_value=None), \
             mock.patch.object(self.beacon, "_tack_landed_urls", return_value=set()), \
             mock.patch.object(self.beacon, "_tack_route_urls", return_value=list(route)), \
             mock.patch.object(self.beacon, "resolve_url", return_value=(url, "label")):
            self.beacon._publish_links(Path("/x"))

    def _refs(self):
        return [e["ref"] for e in self.beacon.read_state_json("deliverables", [])]

    def test_deliverable_url_is_recorded(self):
        self._publish("https://github.com/acme/widgets/pull/42")
        self.assertEqual(self._refs(), ["#42"])

    def test_gitlab_mr_records_bang_ref(self):
        self._publish("https://gitlab.com/acme/widgets/-/merge_requests/17")
        self.assertEqual(self._refs(), ["!17"])

    def test_branch_url_records_nothing(self):
        self._publish("https://github.com/acme/widgets/tree/main")
        self.assertEqual(self._refs(), [])

    def test_project_identity_is_stored_without_the_suffix(self):
        # The stored identity qualifies the ref, so a `#42` suffix on it would
        # render the ref with two numbers.
        self._publish("https://github.com/acme/widgets/pull/42")
        entry = self.beacon.read_state_json("deliverables", [])[0]
        self.assertEqual(entry["project"], "gh:acme/widgets")

    def test_crossing_projects_accumulates_both(self):
        self._publish("https://github.com/acme/widgets/pull/42")
        self._publish("https://github.com/other/otherproj/issues/75",
                      project_full="gh:other/otherproj")
        self.assertEqual(self._refs(), ["#42", "#75"])

    def _snapshot(self, task, provider):
        self.beacon.write_state("resolved", json.dumps(
            {"task": task, "task_provider": provider}))

    def test_a_pinned_task_does_not_title_the_cr(self):
        # One session spans several CRs, so its headline titling each of them
        # gave every entry on the row the same text. The CR's own title comes
        # from its forge record instead.
        self._snapshot("widget migration", "override")
        self._publish("https://github.com/acme/widgets/pull/42")
        self.assertNotIn("title", self.beacon.read_state_json("deliverables", [])[0])
        self.assertEqual(self.beacon._read_links(), {})

    def test_a_publish_asks_for_a_forge_read(self):
        self._publish("https://github.com/acme/widgets/pull/42")
        self.spawn_links_refresh.assert_called()

    def test_fresh_start_drops_the_previous_tenant_list(self):
        # State keys on the pane, which outlives a Claude session. Without the
        # wipe, a fresh session's footer credits it with the prior session's
        # deliverables.
        self._publish("https://github.com/acme/widgets/pull/42")
        self.beacon._wipe_session_for_fresh_start()
        self.assertEqual(self._refs(), [])


class TackRouteAcquisition(BeaconTest):
    """STATUS-03 (#31): the bound tack route — not the branch resolver — is
    what feeds the row. PROV-07 answers "what does this branch point at", so
    work with no branch to be found by (an issue filed from the default branch,
    another project's deliverable the session crossed) reached it not at all.

    Acquisition is scoped to the current session: a route spans the project's
    lifetime and the row spans one Claude session. Offering the whole route made
    HOOK-08a's wipe pointless — the next hook refilled the row with the
    project's shipping history, which a long-lived route holds in full. What the
    scope keeps is the route's *open* work — `pending` as well as `in_progress`
    — since a route commonly carries the tack it is working as pending until
    ship time, and gating on `in_progress` alone emptied the row for whole
    sessions."""

    SESSION_START = "2026-08-03T16:00:00.000+00:00"

    ROUTE = {
        "slug": "cart-rework",
        "tacks": [
            # Shipped in an earlier session: the row must not claim it.
            {"mode": "done", "done_at": "2026-07-01T09:00:00.000Z",
             "deliverable": {"url": "https://github.com/acme/widgets/pull/21"},
             "links": [{"url": "https://github.com/acme/widgets/issues/20"}]},
            # Shipped during this session.
            {"mode": "done", "done_at": "2026-08-03T17:30:00.000Z",
             "deliverable": {"url": "https://github.com/acme/widgets/pull/30"},
             "links": [{"url": "https://github.com/acme/widgets/issues/29"}]},
            {"status": "in_progress",
             "links": [{"url": "https://github.com/other/otherproj/issues/9"},
                       {"url": "https://github.com/acme/widgets/issues/29"}]},
            # Filed, not started: its issue is what the open work answers.
            {"status": "pending",
             "links": [{"url": "https://github.com/acme/widgets/issues/32"}]},
        ],
    }

    def _urls(self, route, started=None):
        if started is not False:
            self.beacon.write_state("session_started_at", started or self.SESSION_START)
        with mock.patch.object(self.beacon, "_route_doc", return_value=route):
            return self.beacon._tack_route_urls()

    def test_this_session_s_deliverables_and_links_gather_in_route_order(self):
        self.assertEqual(self._urls(self.ROUTE), [
            "https://github.com/acme/widgets/pull/30",
            "https://github.com/acme/widgets/issues/29",
            "https://github.com/other/otherproj/issues/9",
            "https://github.com/acme/widgets/issues/32",
        ])

    def test_work_delivered_before_the_session_is_left_off(self):
        urls = self._urls(self.ROUTE)
        self.assertNotIn("https://github.com/acme/widgets/pull/21", urls)
        self.assertNotIn("https://github.com/acme/widgets/issues/20", urls,
                         "a history tack's links go with its deliverable")

    def test_without_a_session_stamp_only_open_tacks_qualify(self):
        # A pane engaged before the stamp existed has no window to test against.
        # Fail toward a thin row rather than a stale one.
        self.assertEqual(self._urls(self.ROUTE, started=False), [
            "https://github.com/other/otherproj/issues/9",
            "https://github.com/acme/widgets/issues/29",
            "https://github.com/acme/widgets/issues/32",
        ])

    def test_a_pending_tack_reaches_the_row(self):
        # A route that marks its tack done only at ship time has nothing
        # in_progress for most of a session; gating on that alone left the row
        # empty exactly while the work was underway.
        route = {"slug": "cart-rework", "tacks": [
            {"status": "pending",
             "deliverable": {"url": "https://github.com/acme/widgets/pull/40"},
             "links": [{"url": "https://github.com/acme/widgets/issues/39"}]},
        ]}
        self.assertEqual(self._urls(route), [
            "https://github.com/acme/widgets/pull/40",
            "https://github.com/acme/widgets/issues/39",
        ])

    def test_no_bound_route_gathers_nothing(self):
        self.assertEqual(self._urls(None), [])

    LOCATION = ("https://github.com/acme/widgets", "widgets")

    def _publish(self, url, route=(), project_full="gh:acme/widgets",
                 bound=None, location=LOCATION):
        # _route_doc is patched even when a test doesn't care: the
        # resolved-URL guard consults it, and unpatched it would shell out to
        # the developer's real `tack tree`. _location_url_at likewise shells to
        # git.
        with mock.patch.object(self.beacon, "_detect_branch_info",
                               return_value=("main", "clean", "", "default")), \
             mock.patch.object(self.beacon, "_project_full_at", return_value=project_full), \
             mock.patch.object(self.beacon, "_iterm_cache_key", return_value=None), \
             mock.patch.object(self.beacon, "_tack_landed_urls", return_value=set()), \
             mock.patch.object(self.beacon, "_route_doc", return_value=bound), \
             mock.patch.object(self.beacon, "_tack_route_urls", return_value=list(route)), \
             mock.patch.object(self.beacon, "_location_url_at", return_value=location), \
             mock.patch.object(self.beacon, "resolve_url", return_value=(url, "label")):
            self.beacon._publish_links(Path("/x"))

    def _entries(self):
        return self.beacon.read_state_json("deliverables", [])

    def test_an_issue_with_no_branch_reaches_the_row(self):
        # The motivating session: on `main`, no open PR, so PROV-07 fell through
        # to the bare repo URL and nothing was recorded.
        self._publish("https://github.com/acme/widgets",
                      route=["https://github.com/acme/widgets/issues/9"])
        self.assertEqual([e["ref"] for e in self._entries()], ["#9"])

    def test_each_entry_carries_the_project_its_own_url_names(self):
        # Stamping cwd's identity on a foreign ref renders another project's #9
        # as if it were local.
        self._publish("https://github.com/acme/widgets",
                      route=["https://github.com/other/otherproj/issues/9"])
        self.assertEqual(self._entries()[0]["project"], "gh:other/otherproj")

    def test_the_resolved_url_is_recorded_last(self):
        # It is the only entry with a live task to title it, and last is
        # furthest from the DELIVERABLES_MAX eviction edge.
        self._publish("https://github.com/acme/widgets/pull/42",
                      route=["https://github.com/acme/widgets/issues/9"])
        self.assertEqual([e["ref"] for e in self._entries()], ["#9", "#42"])

    def test_a_url_in_both_the_route_and_the_resolver_is_recorded_once(self):
        url = "https://github.com/acme/widgets/pull/42"
        self._publish(url, route=[url])
        self.assertEqual([e["ref"] for e in self._entries()], ["#42"])

    def test_a_resolution_that_shipped_in_an_earlier_session_is_not_recorded(self):
        # With no tack in_progress, PROV-07 falls through to the most recently
        # completed deliverable (_tack_url_for step b), so on a route with
        # nothing open it keeps naming work that shipped before this session.
        # Fine as a ↖ web click target, but recording it credits this session
        # with someone else's delivery — the symptom that read as a stale row.
        url = "https://github.com/acme/widgets/pull/33"
        self.beacon.write_state("session_started_at", self.SESSION_START)
        self._publish(url, bound={
            "slug": "beacon",
            "tacks": [{"mode": "done", "done_at": "2026-07-20T09:00:00.000Z",
                       "deliverable": {"url": url}}],
        })
        self.assertEqual(self._entries(), [])

    def test_a_resolution_delivered_during_the_session_is_recorded(self):
        url = "https://github.com/acme/widgets/pull/33"
        self.beacon.write_state("session_started_at", self.SESSION_START)
        self._publish(url, bound={
            "slug": "beacon",
            "tacks": [{"mode": "done", "done_at": "2026-08-03T17:00:00.000Z",
                       "deliverable": {"url": url}}],
        })
        self.assertEqual([e["ref"] for e in self._entries()], ["#33"])

    def test_a_resolution_that_shipped_earlier_is_kept_off_the_link(self):
        # Keeping it out of `deliverables` isn't enough on its own: the link
        # segment falls back to the resolved URL exactly when the row is empty, so
        # a fresh session on an idle route led with a PR that shipped days ago.
        # The location tiers answer instead. `↖ web` resolves at click time and
        # still gets PROV-07's own answer.
        url = "https://github.com/acme/widgets/pull/33"
        self.beacon.write_state("session_started_at", self.SESSION_START)
        self._publish(url, bound={
            "slug": "beacon",
            "tacks": [{"mode": "done", "done_at": "2026-07-20T09:00:00.000Z",
                       "deliverable": {"url": url}}],
        })
        self.assertEqual(self.beacon.read_state("resolved.url"), self.LOCATION[0])
        self.assertEqual(self.beacon.read_state("resolved.url_label"), self.LOCATION[1])

    def test_a_resolution_delivered_during_the_session_stays_on_the_link(self):
        url = "https://github.com/acme/widgets/pull/33"
        self.beacon.write_state("session_started_at", self.SESSION_START)
        self._publish(url, bound={
            "slug": "beacon",
            "tacks": [{"mode": "done", "done_at": "2026-08-03T17:00:00.000Z",
                       "deliverable": {"url": url}}],
        })
        self.assertEqual(self.beacon.read_state("resolved.url"), url)

    def test_the_substituted_location_can_itself_be_a_deliverable(self):
        # The location tiers lead with the forge probe, so a session working a
        # branch whose PR the route hasn't caught up with gets its own ref on the
        # row rather than the route's last delivery.
        self.beacon.write_state("session_started_at", self.SESSION_START)
        self._publish("https://github.com/acme/widgets/pull/33",
                      bound={
                          "slug": "beacon",
                          "tacks": [{"mode": "done", "done_at": "2026-07-20T09:00:00.000Z",
                                     "deliverable": {
                                         "url": "https://github.com/acme/widgets/pull/33"}}],
                      },
                      location=("https://github.com/acme/widgets/pull/40", "widgets#40"))
        self.assertEqual([e["ref"] for e in self._entries()], ["#40"])

    def test_a_resolution_the_route_does_not_hold_is_recorded(self):
        # The guard only rejects known-stale route deliverables. A branch or PR
        # the resolver found on its own is this session's work by construction.
        url = "https://github.com/acme/widgets/pull/99"
        self.beacon.write_state("session_started_at", self.SESSION_START)
        self._publish(url, bound={
            "slug": "beacon",
            "tacks": [{"mode": "done", "done_at": "2026-07-20T09:00:00.000Z",
                       "deliverable": {"url": "https://github.com/acme/widgets/pull/33"}}],
        })
        self.assertEqual([e["ref"] for e in self._entries()], ["#99"])

    def test_a_link_added_to_the_route_is_recorded(self):
        # A link added to the route moves neither the branch nor the resolved
        # URL, so a publish that looked only at those two would have nothing to
        # tell it the deliverable set grew.
        url = "https://github.com/acme/widgets/pull/42"
        self._publish(url, route=[])
        self._publish(url, route=["https://github.com/acme/widgets/issues/9"])
        self.assertEqual([e["ref"] for e in self._entries()], ["#9", "#42"])


class ProjectIdentityFromUrl(BeaconTest):
    """STATUS-03 (#31): an entry's project is derived from its own URL, so a
    ref from another project renders qualified."""

    def test_github(self):
        self.assertEqual(
            self.beacon._project_id_from_url("https://github.com/acme/widgets/pull/42"),
            "gh:acme/widgets")

    def test_a_nested_gitlab_project_keeps_every_segment(self):
        self.assertEqual(
            self.beacon._project_id_from_url(
                "https://gitlab.com/acme/team/widgets/-/issues/7"),
            "gl:acme/team/widgets")

    def test_a_group_scoped_epic_resolves_to_the_group(self):
        self.assertEqual(
            self.beacon._project_id_from_url("https://gitlab.com/groups/acme/-/epics/7"),
            "gl:acme")

    def test_a_non_forge_string_resolves_to_nothing(self):
        self.assertEqual(self.beacon._project_id_from_url("not a url"), "")


class WorkItemAndTrackerRefs(BeaconTest):
    """STATUS-03 (#31): GitLab renamed `/-/issues/<n>` to `/-/work_items/<n>`
    and the API hands back the new form; epics and milestones are the same class
    of thing a session crosses. Sigils follow GitLab's own reference syntax."""

    CASES = (
        ("https://gl.test/a/b/-/work_items/12", "#12", "issue"),
        ("https://gl.test/a/b/-/issues/12", "#12", "issue"),
        ("https://gl.test/groups/a/-/epics/3", "&3", "epic"),
        ("https://gl.test/a/b/-/milestones/5", "%5", "milestone"),
        ("https://gl.test/a/b/-/merge_requests/8", "!8", "cr"),
    )

    def test_ref_and_kind(self):
        for url, ref, kind in self.CASES:
            with self.subTest(url=url):
                self.assertEqual(self.beacon._deliverable_suffix(url), ref)
                self.assertEqual(self.beacon._deliverable_kind(url), kind)


class QualifyDeliverable(BeaconTest):
    """STATUS-03: every ref carries its project, in GitLab's short reference
    form, because one row spans several projects."""

    CASES = (
        ("gh:acme/widgets", "#32", "widgets#32", "own repo"),
        ("gh:other/proj", "#9", "proj#9", "another repo"),
        ("gl:acme", "&7", "acme&7", "group epic"),
        ("gl:acme/platform", "%2", "platform%2", "nested subgroup milestone"),
        ("gh:acme/widgets", "v2.0.0", "widgets v2.0.0", "release"),
        ("", "#9", "#9", "entry with no identity"),
    )

    def test_every_ref_names_its_project(self):
        for owner, ref, want, name in self.CASES:
            with self.subTest(case=name):
                self.assertEqual(
                    self.beacon._qualify_deliverable({"ref": ref, "project": owner}, {}), want)

    def test_no_labels_leaves_the_ref_bare(self):
        self.assertEqual(
            self.beacon._qualify_deliverable({"ref": "!5", "project": "gl:dotnet/ci"}, None), "!5")

    def test_projects_sharing_a_name_are_led_by_enough_path_to_differ(self):
        labels = self.beacon._project_labels(
            ["gl:dotnet/ci", "gl:enterpriseservices/ci", "gl:dotnet/tools"])
        self.assertEqual(labels, {"gl:dotnet/ci": "dotnet/ci",
                                  "gl:enterpriseservices/ci": "enterpriseservices/ci",
                                  "gl:dotnet/tools": "tools"})
        self.assertEqual(self.beacon._qualify_deliverable(
            {"ref": "!5", "project": "gl:dotnet/ci"}, labels), "dotnet/ci!5")

    def test_a_shared_parent_extends_further(self):
        self.assertEqual(
            self.beacon._project_labels(["gl:a/infra/ci", "gl:b/infra/ci"]),
            {"gl:a/infra/ci": "a/infra/ci", "gl:b/infra/ci": "b/infra/ci"})

    def test_a_group_and_a_project_of_its_name(self):
        self.assertEqual(
            self.beacon._project_labels(["gl:acme", "gl:other/acme"]),
            {"gl:acme": "acme", "gl:other/acme": "other/acme"})


class OriginUrlMemo(BeaconTest):
    """A single `_publish_links` resolves the origin four times over. The remote
    cannot change inside a hook process, so the lookup is memoized per root."""

    def test_repeated_lookups_shell_out_once(self):
        completed = subprocess.CompletedProcess(
            [], 0, stdout="git@github.com:acme/widgets.git\n", stderr="")
        self.beacon._ORIGIN_URL_CACHE.clear()
        with mock.patch.object(self.beacon.subprocess, "run",
                               return_value=completed) as run:
            first = self.beacon._origin_url_at("/work/widgets")
            second = self.beacon._origin_url_at("/work/widgets")
        self.assertEqual(first, "git@github.com:acme/widgets.git")
        self.assertEqual(second, first)
        self.assertEqual(run.call_count, 1)

    def test_distinct_roots_are_cached_separately(self):
        self.beacon._ORIGIN_URL_CACHE.clear()
        outs = [subprocess.CompletedProcess([], 0, stdout=f"{r}.git\n", stderr="")
                for r in ("a", "b")]
        with mock.patch.object(self.beacon.subprocess, "run", side_effect=outs):
            self.assertEqual(self.beacon._origin_url_at("/work/a"), "a.git")
            self.assertEqual(self.beacon._origin_url_at("/work/b"), "b.git")

    def test_missing_origin_caches_empty(self):
        failed = subprocess.CompletedProcess([], 1, stdout="", stderr="")
        self.beacon._ORIGIN_URL_CACHE.clear()
        with mock.patch.object(self.beacon.subprocess, "run",
                               return_value=failed) as run:
            self.assertEqual(self.beacon._origin_url_at("/work/bare"), "")
            self.assertEqual(self.beacon._origin_url_at("/work/bare"), "")
        self.assertEqual(run.call_count, 1)


class DropDeliverable(BeaconTest):
    """CMD-24 (#31): a wider acquisition path records refs the session only
    mentioned, and the row is capped — so noise left in place evicts real work."""

    URL = "https://github.com/acme/widgets/issues/9"

    def _touch(self, ref, url, project="gh:acme/widgets"):
        with mock.patch.object(self.beacon, "_tack_landed_urls", return_value=set()):
            self.beacon._record_deliverable(ref, url, project)

    def _drop(self, ref):
        self.beacon.cmd_drop(types.SimpleNamespace(ref=ref))

    def _refs(self):
        return [e["ref"] for e in self.beacon.read_state_json("deliverables", [])]

    def test_the_named_entry_goes_and_the_rest_stay(self):
        self._touch("#9", self.URL)
        self._touch("#42", "https://github.com/acme/widgets/pull/42")
        self._drop("#9")
        self.assertEqual(self._refs(), ["#42"])

    def test_a_qualified_ref_names_the_same_entry(self):
        # The row renders every entry qualified, so that is the string the
        # user has in front of them to type.
        self._touch("#9", self.URL, project="gh:other/otherproj")
        self._drop("otherproj#9")
        self.assertEqual(self._refs(), [])

    def test_a_ref_led_by_more_of_its_path_names_the_same_entry(self):
        # The row counts the session's own project too: a home sharing the
        # entry's last segment leads it with more of its path, and that
        # longer form is the one on screen.
        self.beacon.write_state("resolved.project_id", "gl:dotnet/ci")
        self._touch("!3", "https://gitlab.com/enterpriseservices/ci/-/merge_requests/3",
                    project="gl:enterpriseservices/ci")
        self._drop("enterpriseservices/ci!3")
        self.assertEqual(self._refs(), [])

    def test_a_dropped_entry_does_not_come_back(self):
        # The route is re-read every publish; without remembering the removal
        # the entry returns on the next turn and drop reads as broken.
        self._touch("#9", self.URL)
        self._drop("#9")
        self._touch("#9", self.URL)
        self.assertEqual(self._refs(), [])

    def test_an_unknown_ref_exits_nonzero(self):
        self._touch("#9", self.URL)
        with self.assertRaises(SystemExit) as ctx, \
             mock.patch.object(self.beacon.sys, "stderr", io.StringIO()):
            self._drop("#404")
        self.assertEqual(ctx.exception.code, 2)
        self.assertEqual(self._refs(), ["#9"])

    def test_a_fresh_session_forgets_what_was_dropped(self):
        self._touch("#9", self.URL)
        self._drop("#9")
        self.beacon._wipe_session_for_fresh_start()
        self._touch("#9", self.URL)
        self.assertEqual(self._refs(), ["#9"])


class ASessionCarriesItsOwnLinks(BeaconTest):
    """CMD-34 / STATUS-11: links the user puts on this session's panel."""

    TODAY = "https://tracker.example.com/today"

    def _link(self, *argv):
        out = io.StringIO()
        with mock.patch.object(sys, "argv", ["beacon", "link", *argv]), \
             contextlib.redirect_stdout(out):
            self.beacon.main()
        return out.getvalue()

    def _refused(self, *argv):
        before = self.beacon.read_state("links")
        with self.assertRaises(SystemExit) as caught:
            self._link(*argv)
        self.assertEqual(self.beacon.read_state("links"), before)
        return str(caught.exception.code)

    def test_a_link_set_reaches_the_panel_whole(self):
        url = self.TODAY + "?q=" + "x" * 200
        self._link("set", "today", url)
        self.assertEqual(self.beacon._status_panel_payload()["links"],
                         [{"label": "today", "url": url, "emoji": "🔗"}])

    def test_the_emoji_is_apart_from_the_label_and_outlives_a_new_url(self):
        self._link("set", "today", self.TODAY, "--emoji", "🔖")
        self._link("set", "today", self.TODAY + "/2")
        self.assertEqual(self.beacon.read_session_links(),
                         [{"label": "today", "url": self.TODAY + "/2", "emoji": "🔖"}])
        self._link("set", "today", self.TODAY, "--emoji", "👩‍💻")
        self.assertEqual(self.beacon.read_session_links()[0]["emoji"], "👩‍💻")
        for bad in ("today", "", "7", "🔖" * 9):
            self.assertIn("takes one emoji", self._refused("set", "today", self.TODAY, "--emoji", bad))
        self.assertIn("goes with `link set`", self._refused("clear", "today", "--emoji", "🔖"))
        self._link("clear", "today")
        self.assertEqual(self.beacon.read_session_links(), [])

    def test_with_none_set_the_panel_gets_an_empty_list(self):
        self.assertEqual(self.beacon._status_panel_payload()["links"], [])

    def test_the_same_label_moves_the_link_and_keeps_its_place(self):
        self._link("set", "today", self.TODAY)
        self._link("set", "runbook", "https://example.com/runbook")
        self._link("set", "today", self.TODAY + "/2")
        self.assertEqual(self._link().splitlines(),
                         [f"🔗 today  {self.TODAY}/2", "🔗 runbook  https://example.com/runbook"])

    def test_clear_takes_one_or_all(self):
        for label in ("a", "b", "c"):
            self._link("set", label, self.TODAY)
        self._link("clear", "b")
        self.assertEqual([e["label"] for e in self.beacon.read_session_links()], ["a", "c"])
        self.assertIn("no link labeled 'b'", self._refused("clear", "b"))
        self._link("clear")
        self.assertEqual(self.beacon.read_session_links(), [])

    def test_what_the_panel_cannot_carry_is_refused(self):
        for i in range(self.beacon.LINKS_MAX):
            self._link("set", str(i), self.TODAY)
        self.assertIn("at most 4", self._refused("set", "fifth", self.TODAY))
        self._link("clear", "0")
        self.assertIn("at most 24", self._refused("set", "x" * 25, self.TODAY))
        self.assertIn("label is required", self._refused("set", " ", self.TODAY))
        self.assertIn("a label and a URL", self._refused("set", "daily", "tracker", self.TODAY))
        for url in ("javascript:alert(1)", "tracker.example.com", "https://", "https://a b"):
            self.assertIn("not an http(s) URL", self._refused("set", "bad", url))

    def test_control_characters_never_reach_the_link(self):
        self._link("set", "to\x1bday", self.TODAY + "\x07")
        self.assertEqual(self.beacon.read_session_links(), [{"label": "today", "url": self.TODAY, "emoji": "🔗"}])

    def test_another_session_shows_none_of_them(self):
        self._link("set", "today", self.TODAY)
        with mock.patch.dict(os.environ, {"ITERM_SESSION_ID": "another-pane"}):
            self.assertEqual(self.beacon._status_panel_payload()["links"], [])

    def test_a_fresh_start_clears_them_and_the_panel_drops_them_before_it_lands(self):
        self.beacon.write_state("claude_session_id", "sess-old")
        self._link("set", "today", self.TODAY)
        self.assertEqual(self.beacon._status_panel_payload(asking="sess-new")["links"], [])
        self.beacon._wipe_session_for_fresh_start()
        self.assertEqual(self.beacon.read_session_links(), [])


class TextFilesNameTheirEncoding(unittest.TestCase):
    """beacon writes its state as UTF-8, and a read that names no encoding takes
    the machine's: cp1252 on Windows before Python 3.15, where a `🔗` came back
    garbled or raised. macOS and Linux default to UTF-8, so no other test sees
    a missing one there."""

    def _unnamed(self, source):
        found = []
        for call in ast.walk(ast.parse(source)):
            if not (isinstance(call, ast.Call) and isinstance(call.func, ast.Attribute)):
                continue
            name = call.func.attr
            if name not in ("read_text", "write_text", "open") or any(k.arg == "encoding" for k in call.keywords):
                continue
            if name == "open":
                # `os.open` answers a descriptor and has no encoding to name.
                if isinstance(call.func.value, ast.Name) and call.func.value.id == "os":
                    continue
                mode = call.args[0].value if call.args and isinstance(call.args[0], ast.Constant) else "r"
                if "b" in str(mode):
                    continue
            found.append(call.lineno)
        return found

    def test_every_text_read_and_write_does(self):
        source = (REPO_ROOT / "scripts" / "beacon").read_text(encoding="utf-8")
        self.assertEqual(self._unnamed(source), [], "scripts/beacon lines with no encoding=")

    def test_the_check_tells_text_from_bytes(self):
        self.assertEqual(self._unnamed('p.read_text()\np.write_text(v)\np.open("a")\np.open()'), [1, 2, 3, 4])
        self.assertEqual(self._unnamed('p.read_text(encoding="utf-8")\np.open("rb")\nos.open(p, 0)'), [])


class SavedTextSurvivesAnotherDefaultEncoding(BeaconTest):
    """What beacon saves reads back whole where the machine's default encoding
    isn't UTF-8. Each test runs beacon in a child process, since python settles
    that default once, at startup: ASCII under the C locale on macOS and Linux,
    the system's code page on Windows."""

    NOTE = "café — waiting on review 🔖"

    def setUp(self):
        super().setUp()
        self.home = self.data_dir / "home"
        self.home.mkdir()

    def _child(self, body: str):
        """Run `body` with `beacon` loaded, and return what it left in `answer`."""
        script = "\n".join([
            "import importlib.machinery, importlib.util, json, locale, pathlib",
            f"loader = importlib.machinery.SourceFileLoader('beacon', {str(BEACON_PATH)!a})",
            "beacon = importlib.util.module_from_spec(importlib.util.spec_from_loader('beacon', loader))",
            "loader.exec_module(beacon)",
            body,
            "print(json.dumps(answer))",
        ])
        env = {**os.environ, "LC_ALL": "C", "PYTHONUTF8": "0", "PYTHONCOERCECLOCALE": "0",
               "PYTHONIOENCODING": "utf-8", "PYTHONDONTWRITEBYTECODE": "1",
               "HOME": str(self.home), "USERPROFILE": str(self.home)}
        r = subprocess.run([sys.executable, "-c", script], env=env, capture_output=True,
                           encoding="utf-8", timeout=30)
        self.assertEqual(r.returncode, 0, r.stderr)
        return json.loads(r.stdout.splitlines()[-1])

    def test_the_child_really_defaults_to_something_else(self):
        default = self._child("answer = locale.getpreferredencoding(False)")
        self.assertNotIn(default.lower().replace("-", ""), ("utf8", "cp65001"))

    def test_a_modes_note(self):
        self.assertEqual(self._child(
            f"beacon.write_mode('pause', {self.NOTE!a})\n"
            "answer = beacon.read_state_json('mode', {})['note']"), self.NOTE)

    def test_a_task(self):
        self.assertEqual(self._child(
            f"beacon.write_state('override.task', {self.NOTE!a})\n"
            "answer = beacon.read_state('override.task')"), self.NOTE)

    def test_another_sessions_state(self):
        """The read behind `wip` and the dashboard, which cross sessions."""
        self.beacon.STATE_DIR.mkdir(parents=True, exist_ok=True)
        (self.beacon.STATE_DIR / "abcdef01.override.task").write_text(self.NOTE, encoding="utf-8")
        self.assertEqual(self._child("answer = beacon._read_state_for('abcdef01', 'override.task')"), self.NOTE)

    def test_an_edit_keeps_the_rest_of_the_user_config(self):
        path = self.beacon._config_file()
        path.parent.mkdir(parents=True, exist_ok=True)
        mine = {"buttons": {"web": {"label": self.NOTE}}}
        path.write_text(json.dumps(mine, ensure_ascii=False), encoding="utf-8")
        self._child("data = beacon._config_for_edit()\n"
                    "data['badge'] = True\n"
                    "beacon._save_config(data)\n"
                    "answer = None")
        self.assertEqual(json.loads(path.read_text(encoding="utf-8")), {**mine, "badge": True})

    def test_an_edit_keeps_the_rest_of_claude_codes_settings(self):
        settings = self.home / "settings.json"
        settings.write_text(json.dumps({"statusLine": {"command": "beacon statusline"}, "greeting": self.NOTE},
                                       ensure_ascii=False), encoding="utf-8")
        self._child(f"beacon._retire_statusline(pathlib.Path({str(settings)!a}))\nanswer = None")
        self.assertEqual(json.loads(settings.read_text(encoding="utf-8")), {"greeting": self.NOTE})

    def test_a_reinstall_updates_its_own_zshrc_line_and_keeps_the_rest(self):
        """The line is found by a comment holding a `·`, so a garbled read adds
        a second one rather than updating the first."""
        zshrc = self.home / ".zshrc"
        sentinel = self.beacon._SHELL_SENTINEL
        zshrc.write_text(f'# {self.NOTE}\nsource "/old/beacon.zsh"  {sentinel}\n', encoding="utf-8")
        self._child("beacon._install_shell_source()\nanswer = None")
        kept, source, *extra = zshrc.read_text(encoding="utf-8").splitlines()
        self.assertEqual(kept, f"# {self.NOTE}")
        self.assertIn(str(REPO_ROOT / "shell" / "beacon.zsh"), source)
        self.assertEqual(extra, [])


class DropAnnouncedCR(BeaconTest):
    """CMD-24 (#53): one announcement lands in `announced.cr`, `resolved.url` /
    `resolved.url_label`, and the row. Dropping only the row entry left the
    footer linking a CR the user had just removed, until a new session."""

    CR = "https://github.com/o/r/pull/3533"
    OTHER = "https://github.com/acme/widgets/pull/42"

    def _announce(self, url=CR):
        self.beacon.write_state("announced.cr", json.dumps(
            {"uri": url, "title": "", "root": "/work/beacon"}))

    def _resolve(self, url, label):
        self.beacon.write_state("resolved.url", url)
        self.beacon.write_state("resolved.url_label", label)

    def _touch(self, ref, url, project="gh:o/r"):
        with mock.patch.object(self.beacon, "_tack_landed_urls", return_value=set()):
            self.beacon._record_deliverable(ref, url, project)

    def _drop(self, ref):
        self.beacon.cmd_drop(types.SimpleNamespace(ref=ref))

    def test_dropping_the_announced_cr_clears_its_link(self):
        self._announce()
        self._resolve(self.CR, "#3533")
        self._touch("#3533", self.CR)
        self._drop("#3533")
        self.assertIsNone(self.beacon.read_state("announced.cr"))
        self.assertIsNone(self.beacon.read_state("resolved.url"))
        self.assertIsNone(self.beacon.read_state("resolved.url_label"))
        self.assertEqual(
            self.beacon._statusline_link_segment(self.beacon._row_entries(self.beacon._read_links())), "")

    def test_the_announced_url_drops_with_no_row_entry_left(self):
        # A session whose row entry is already dropped has nothing left on
        # the row to match, and the URL is the one handle it has.
        self._announce()
        self._resolve(self.CR, "#3533")
        self._drop(self.CR)
        self.assertIsNone(self.beacon.read_state("announced.cr"))
        self.assertIsNone(self.beacon.read_state("resolved.url"))
        self.assertIn(self.CR, self.beacon.read_state_json("deliverables.dropped", []))

    def test_dropping_another_deliverable_leaves_the_announcement(self):
        self._announce()
        self._resolve(self.CR, "#3533")
        self._touch("#42", self.OTHER, project="gh:acme/widgets")
        self._drop(self.OTHER)
        self.assertEqual(self.beacon.read_state_json("announced.cr", {})["uri"], self.CR)
        self.assertEqual(self.beacon.read_state("resolved.url"), self.CR)
        self.assertEqual(self.beacon.read_state("resolved.url_label"), "#3533")

    def test_a_resolved_link_naming_something_else_stays(self):
        self._announce()
        self._resolve(self.OTHER, "#42")
        self._touch("#3533", self.CR)
        self._drop("#3533")
        self.assertIsNone(self.beacon.read_state("announced.cr"))
        self.assertEqual(self.beacon.read_state("resolved.url"), self.OTHER)
        self.assertEqual(self.beacon.read_state("resolved.url_label"), "#42")


class ConfigurableCodeButton(BeaconTest):
    """STATUS-BAR-07 (#25): the `↗ code` button's editor comes from the user
    config, read at click time so changing it needs no reinstall."""

    def _config(self, **keys):
        d = Path(self._tmp.name) / "cfg"
        (d / "beacon").mkdir(parents=True, exist_ok=True)
        (d / "beacon" / "config.json").write_text(json.dumps(keys))
        return mock.patch.dict(os.environ, {"XDG_CONFIG_HOME": str(d)})

    def _button(self, name, **fields):
        return self._config(buttons={name: fields})

    def test_default_is_a_bare_code_invocation(self):
        with self._config():
            self.assertEqual(self.beacon._code_launch_argv(), ["code"])

    def test_default_carries_no_option_the_vscode_cli_does_not_know(self):
        # An option VS Code's CLI doesn't recognize is forwarded to
        # Electron/Chromium, and on a cold start (no instance running) that
        # makes VS Code drop the directory positional and open a Welcome
        # window instead — so the button lands nowhere. `--maximized` was such
        # an option, and it never maximized either: VS Code has no CLI flag for
        # window state (that is `window.newWindowDimensions` in settings).
        # Ship a bare program; startup options are the user's to add knowingly.
        self.assertEqual([a for a in self.beacon._code_launch_argv() if a.startswith("-")], [])

    def test_cmd_is_honored(self):
        with self._button("code", cmd="subl -n -w"):
            self.assertEqual(self.beacon._code_launch_argv(), ["subl", "-n", "-w"])

    def test_cmd_is_shell_quoted(self):
        with self._button("code", cmd='ed -a "two words"'):
            self.assertEqual(self.beacon._code_launch_argv(), ["ed", "-a", "two words"])

    def test_a_bare_program_passes_no_arguments(self):
        # The single-string cmd is how "no arguments" is said now — it replaces
        # the explicit empty argument list that used to mean the same thing.
        with self._button("code", cmd="mate"):
            self.assertEqual(self.beacon._code_launch_argv(), ["mate"])

    def test_editor_off_path_is_found_via_the_login_shell(self):
        # The regression: a status-bar action shell inherits iTerm2's PATH, so
        # `code` in /opt/homebrew/bin is invisible to shutil.which and the
        # button failed for everyone whose editor lives outside /usr/bin.
        calls = []

        def fake_run(argv, **kw):
            calls.append(argv)
            return types.SimpleNamespace(returncode=0, stdout="/opt/homebrew/bin/code\n",
                                         stderr=b"")

        with self._config(), \
             mock.patch.object(self.beacon.shutil, "which", return_value=None), \
             mock.patch.dict(os.environ, {"SHELL": "/bin/zsh"}), \
             mock.patch.object(self.beacon.os, "access", return_value=True), \
             mock.patch.object(self.beacon.subprocess, "run", fake_run):
            self.assertEqual(self.beacon._resolve_editor("code"), "/opt/homebrew/bin/code")
        self.assertEqual(calls[0][:2], ["/bin/zsh", "-lc"])

    def test_an_absolute_editor_path_skips_lookup_entirely(self):
        with mock.patch.object(self.beacon.os, "access", return_value=True):
            self.assertEqual(self.beacon._resolve_editor("/Apps/ed"), "/Apps/ed")

    def test_unresolvable_editor_exits_with_an_actionable_message(self):
        # No `open -a` fallback (the repo's no-fallbacks convention): the button
        # surfaces this text in its alert so the user knows what to set.
        with self._button("code", cmd="beacon-no-such-editor"), \
             mock.patch.object(self.beacon.shutil, "which", return_value=None):
            with self.assertRaises(SystemExit) as cm:
                self.beacon.cmd_open_code(self.beacon.argparse.Namespace(dir="/tmp"))
        msg = str(cm.exception)
        self.assertIn("beacon-no-such-editor", msg)
        self.assertIn("buttons.code.cmd", msg)

    def test_launch_passes_args_then_directory(self):
        calls = []

        def fake_run(argv, **kw):
            calls.append(argv)
            return types.SimpleNamespace(returncode=0, stderr=b"")

        with self._button("code", cmd="subl -n"), \
             mock.patch.object(self.beacon.shutil, "which", return_value="/bin/subl"), \
             mock.patch.object(self.beacon.subprocess, "run", fake_run):
            self.beacon.cmd_open_code(self.beacon.argparse.Namespace(dir="/work/repo"))
        self.assertEqual(calls, [["/bin/subl", "-n", "/work/repo"]])

    def test_nonzero_exit_is_surfaced(self):
        with self._config(), \
             mock.patch.object(self.beacon.shutil, "which", return_value="/bin/code"), \
             mock.patch.object(self.beacon.subprocess, "run", lambda a, **k: types.SimpleNamespace(
                 returncode=3, stderr=b"boom")):
            with self.assertRaises(SystemExit) as cm:
                self.beacon.cmd_open_code(self.beacon.argparse.Namespace(dir="/tmp"))
        self.assertIn("boom", str(cm.exception))

class PaletteDocMatchesCode(unittest.TestCase):
    """docs/palette.md documents the status line's SGR roles and names the
    constants that carry them. Renaming one in `scripts/beacon` without touching
    the doc leaves a reader chasing an identifier that no longer exists — the
    same drift the page's "keep the hexes in sync" note guards for the pane."""

    NAMES = ("STATUSLINE_CR_SGR", "STATUSLINE_ISSUE_SGR", "STATUSLINE_DELIVERED_SGR",
             "STATUSLINE_VERB_SGR", "STATUSLINE_TITLE_SGR")

    def test_every_constant_the_palette_cites_exists(self):
        palette = (REPO_ROOT / "docs" / "palette.md").read_text(encoding="utf-8")
        src = (REPO_ROOT / "scripts" / "beacon").read_text(encoding="utf-8")
        for name in self.NAMES:
            with self.subTest(name=name):
                self.assertIn(name, palette, f"{name} missing from docs/palette.md")
                self.assertIn(f"{name} = ", src, f"{name} missing from scripts/beacon")

    def test_documented_sgr_values_match_the_code(self):
        palette = (REPO_ROOT / "docs" / "palette.md").read_text(encoding="utf-8")
        beacon = _load_beacon(REPO_ROOT / "tests")
        # The page prints the codes (`SGR 1;36`); a value edited in one place
        # only is exactly what a reader would trust and get wrong.
        for name in ("STATUSLINE_CR_SGR", "STATUSLINE_ISSUE_SGR"):
            with self.subTest(name=name):
                self.assertIn(f"SGR {getattr(beacon, name)}", palette)


class OpenUrlCommand(BeaconTest):
    """STATUS-BAR-08 / CMD-14: `open-url [dir]` opens the project page of the
    directory it is given, resolved at click time, so it is correct in a pane
    beacon isn't tracking."""

    def _config(self, **keys):
        d = Path(self._tmp.name) / "webcfg"
        (d / "beacon").mkdir(parents=True, exist_ok=True)
        (d / "beacon" / "config.json").write_text(json.dumps(keys))
        return mock.patch.dict(os.environ, {"XDG_CONFIG_HOME": str(d)})

    def _web_button(self, cmd):
        return self._config(buttons={"web": {"cmd": cmd}})

    def test_resolves_against_the_directory_argument(self):
        seen = {}

        def fake_remote(cwd):
            seen["cwd"] = str(cwd)
            return "https://x.test/acme/widgets"

        with self._config(), \
             mock.patch.object(self.beacon, "_git_remote_url_normalized", fake_remote), \
             mock.patch.object(self.beacon.subprocess, "run",
                               lambda a, **k: types.SimpleNamespace(returncode=0, stderr=b"")), \
             contextlib.redirect_stdout(io.StringIO()):
            self.beacon.cmd_open_url(self.beacon.argparse.Namespace(dir="/work/repo"))
        # The arg round-trips through Path, which normalizes separators — so
        # compare against the platform's own rendering, not a POSIX literal.
        self.assertEqual(seen["cwd"], str(Path("/work/repo")))

    def _opened(self):
        """The argv `open-url` hands to `open` for /work/repo, with no button cmd."""
        calls = []

        def fake_run(argv, **kw):
            calls.append(argv)
            return types.SimpleNamespace(returncode=0, stderr=b"")

        with self._config(), \
             mock.patch.object(self.beacon.subprocess, "run", fake_run), \
             contextlib.redirect_stdout(io.StringIO()):
            self.beacon.cmd_open_url(self.beacon.argparse.Namespace(dir="/work/repo"))
        return calls[-1]

    def test_opens_the_project_page_while_the_branch_has_an_open_pr(self):
        # The open PR is the status line's link (STATUS-02); the button
        # opens the repo's front page whatever the session is working on (#63).
        with mock.patch.object(self.beacon, "_git_remote_url_normalized",
                               return_value="https://x.test/acme/widgets"), \
             mock.patch.object(self.beacon, "_forge_url",
                               return_value=("https://x.test/acme/widgets/pull/7", "#7")):
            self.assertEqual(self._opened(), ["open", "https://x.test/acme/widgets"])

    def test_opens_the_project_page_with_a_tack_deliverable_in_progress(self):
        route = {"tacks": [{"status": "in_progress",
                            "deliverable": {"url": "https://x.test/acme/widgets/pull/9"}}]}
        with mock.patch.object(self.beacon, "_git_remote_url_normalized",
                               return_value="https://x.test/acme/widgets"), \
             mock.patch.object(self.beacon, "_route_doc", return_value=route):
            self.assertEqual(self._opened(), ["open", "https://x.test/acme/widgets"])

    def test_the_default_does_not_consult_prov_07(self):
        with mock.patch.object(self.beacon, "_git_remote_url_normalized",
                               return_value="https://x.test/acme/widgets"), \
             mock.patch.object(self.beacon, "resolve_url",
                               side_effect=AssertionError("must not resolve PROV-07")):
            self._opened()

    def test_a_directory_with_no_origin_exits_through_the_alert_path(self):
        with self._config(), \
             mock.patch.object(self.beacon, "_git_remote_url_normalized", return_value=""), \
             mock.patch.object(self.beacon.subprocess, "run",
                               side_effect=AssertionError("must not open anything")):
            with self.assertRaises(SystemExit) as cm:
                self.beacon.cmd_open_url(self.beacon.argparse.Namespace(dir="/work/repo"))
        self.assertIn(str(Path("/work/repo")), str(cm.exception))
        self.assertIn("origin", str(cm.exception))

    def test_a_browser_it_starts_does_not_inherit_the_callers_environment(self):
        # `open` passes the caller's environment to an app it launches, so a
        # browser started from a Claude Code session would carry its variables.
        calls = []

        def fake_run(argv, **kw):
            calls.append((argv, kw))
            return types.SimpleNamespace(returncode=0, stderr=b"")

        with self._config(), \
             mock.patch.object(self.beacon, "_git_remote_url_normalized",
                               return_value="https://x.test/acme/widgets"), \
             mock.patch.object(self.beacon.subprocess, "run", fake_run), \
             contextlib.redirect_stdout(io.StringIO()):
            self.beacon.cmd_open_url(self.beacon.argparse.Namespace(dir="/work/repo"))
        [(argv, kw)] = calls
        self.assertEqual(argv, ["open", "https://x.test/acme/widgets"])
        self.assertEqual(kw.get("env"), {})

    def test_a_configured_cmd_runs_in_that_directory(self):
        # `git web` and friends already exist on plenty of machines; beacon has
        # no business relitigating where the button should go.
        calls = []

        def fake_run(argv, **kw):
            calls.append((argv, kw.get("cwd")))
            return types.SimpleNamespace(returncode=0, stdout="", stderr="")

        with self._web_button("git web"), \
             mock.patch.object(self.beacon, "_resolve_editor", return_value="/usr/bin/git"), \
             mock.patch.object(self.beacon.subprocess, "run", fake_run):
            self.beacon.cmd_open_url(self.beacon.argparse.Namespace(dir="/work/repo"))
        self.assertEqual(calls, [(["/usr/bin/git", "web"], str(Path("/work/repo")))])

    def test_a_configured_cmd_takes_precedence_over_beacons_own_resolution(self):
        with self._web_button("git web"), \
             mock.patch.object(self.beacon, "_resolve_editor", return_value="/usr/bin/git"), \
             mock.patch.object(self.beacon, "resolve_url",
                               side_effect=AssertionError("must not resolve")), \
             mock.patch.object(self.beacon.subprocess, "run",
                               lambda a, **k: types.SimpleNamespace(returncode=0, stdout="", stderr="")):
            self.beacon.cmd_open_url(self.beacon.argparse.Namespace(dir="/work/repo"))

    def test_an_unresolvable_cmd_names_the_config_key(self):
        with self._web_button("nope-not-here"), \
             mock.patch.object(self.beacon, "_resolve_editor", return_value=None):
            with self.assertRaises(SystemExit) as cm:
                self.beacon.cmd_open_url(self.beacon.argparse.Namespace(dir="/work/repo"))
        self.assertIn("buttons.web.cmd", str(cm.exception))


class BranchIdentity(unittest.TestCase):
    """STATUS-BAR-03 (#20): _detect_branch_info classifies the checked-out
    branch as "default" (origin/HEAD, else main/master/trunk) or "feature" —
    the axis the hybrid branch coloring routes on."""

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.beacon = _load_beacon(Path(self._tmp.name))
        self.addCleanup(self._tmp.cleanup)
        self.repo = tempfile.TemporaryDirectory()
        self.addCleanup(self.repo.cleanup)
        self._git("init", "-q", "-b", "main")
        self._git("config", "user.email", "t@t.co")
        self._git("config", "user.name", "t")
        Path(self.repo.name, "f").write_text("a\n")
        self._git("add", "f")
        self._git("commit", "-qm", "init")
        self._git("update-ref", "refs/remotes/origin/main", "main")
        self._git("symbolic-ref", "refs/remotes/origin/HEAD", "refs/remotes/origin/main")

    def _git(self, *args):
        subprocess.run(["git", *args], cwd=self.repo.name, check=True,
                       capture_output=True, text=True)

    def test_default_branch_is_default(self):
        *_rest, identity = self.beacon._detect_branch_info(Path(self.repo.name))
        self.assertEqual(identity, "default")

    def test_feature_branch_is_feature(self):
        self._git("checkout", "-q", "-b", "topic")
        *_rest, identity = self.beacon._detect_branch_info(Path(self.repo.name))
        self.assertEqual(identity, "feature")


class SessionAnchor(BeaconTest):
    """HOOK-08 / HOOK-08b: SessionStart persists the navigational anchor
    (`anchor.cwd` / `anchor.project`); Stop re-resolves chips from the
    persisted anchor cwd, not the turn's payload cwd. Without the persisted
    anchor the session's identity is only implicit in Claude's per-hook
    payload — the landmine this guards against."""

    def setUp(self):
        super().setUp()
        self.chip_cwds: list[str] = []
        p = mock.patch.object(
            self.beacon, "_publish_links",
            # Normalize separators: str(Path("/x")) is "\\x" on Windows, and the
            # fixtures below use POSIX paths. The tests verify anchor logic, not
            # path formatting.
            side_effect=lambda cwd: self.chip_cwds.append(str(cwd).replace("\\", "/")),
        )
        p.start()
        self.addCleanup(p.stop)

    def _fire(self, event: str, payload: dict):
        args = mock.Mock(event=event)
        with mock.patch.object(sys, "stdin", io.StringIO(json.dumps(payload))):
            self.beacon.cmd_hook(args)

    def test_session_start_persists_anchor(self):
        self._fire("SessionStart", {"cwd": "/work/acme/widget", "source": "startup"})
        self.assertEqual(self.beacon.read_state("anchor.cwd").replace("\\", "/"),
                         "/work/acme/widget")
        # _project_name_at is mocked to "acme/widget" in BeaconTest.
        self.assertEqual(self.beacon.read_state("anchor.project"), "acme/widget")

    def test_stop_resolves_chips_from_anchor_not_payload(self):
        self.beacon.write_state("anchor.cwd", "/anchored/dir")
        self.chip_cwds.clear()
        self._fire("Stop", {"cwd": "/some/other/dir"})
        self.assertEqual(
            self.chip_cwds, ["/anchored/dir"],
            "Stop must resolve chips from the persisted anchor cwd, not the payload cwd",
        )

    def test_stop_falls_back_to_payload_cwd_without_anchor(self):
        self.chip_cwds.clear()
        self._fire("Stop", {"cwd": "/payload/dir"})
        self.assertEqual(self.chip_cwds, ["/payload/dir"])

    def test_session_start_anchors_discovered_icon(self):
        # PROV-08: SessionStart records the discovered project icon path.
        with mock.patch.object(self.beacon, "_discover_icon_at",
                               return_value="/work/acme/widget/docs/favicon.svg"):
            self._fire("SessionStart", {"cwd": "/work/acme/widget", "source": "startup"})
        self.assertEqual(self.beacon.read_state("anchor.icon"),
                         "/work/acme/widget/docs/favicon.svg")

    def test_session_start_clears_stale_icon_anchor(self):
        # A reused pane whose new project ships no icon must not inherit the
        # prior tenant's anchored icon.
        self.beacon.write_state("anchor.icon", "/old/favicon.svg")
        with mock.patch.object(self.beacon, "_discover_icon_at", return_value=None):
            self._fire("SessionStart", {"cwd": "/work/acme/widget", "source": "startup"})
        self.assertIsNone(self.beacon.read_state("anchor.icon"))


class ProjectIconDiscovery(BeaconTest):
    """PROV-08: the icon is found at a conventional path under the project root,
    a Claude Code plugin's `.claude-plugin/icon.svg` among them."""

    def setUp(self):
        super().setUp()
        home = tempfile.TemporaryDirectory()
        self.addCleanup(home.cleanup)
        patcher = mock.patch("pathlib.Path.home", return_value=Path(home.name).resolve())
        patcher.start()
        self.addCleanup(patcher.stop)
        self.root = Path(home.name).resolve() / "acme-widget"
        (self.root / ".git").mkdir(parents=True)

    def _place(self, rel):
        path = self.root / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("<svg/>")
        return str(path)

    def test_a_plugin_icon_is_found(self):
        icon = self._place(".claude-plugin/icon.svg")
        self.assertEqual(self.beacon._discover_icon_at(self.root), icon)

    def test_a_docs_favicon_comes_first(self):
        favicon = self._place("docs/favicon.svg")
        self._place(".claude-plugin/icon.svg")
        self.assertEqual(self.beacon._discover_icon_at(self.root), favicon)


class ProjectOutsideAProject(BeaconTest):
    """PROV-01 / PROV-06: the `dir` tier names a *project root*. Where no
    marker is found the chain falls through to the abbreviated path, so a
    session parked in a scratch directory reads as `/tmp`, not `tmp`."""

    def _root(self, *parts) -> Path:
        d = Path(self._tmp.name).joinpath("home", *parts)
        d.mkdir(parents=True, exist_ok=True)
        return d

    def test_the_dir_tier_names_the_project_root(self):
        root = self._root("widgets")
        (root / ".git").mkdir()
        nested = self._root("widgets", "src")
        with mock.patch("pathlib.Path.home", return_value=root.parent):
            self.assertEqual(self.beacon.p_project_dir(nested), "widgets")

    def test_the_dir_tier_is_empty_without_a_marker(self):
        scratch = self._root("scratch")
        with mock.patch("pathlib.Path.home", return_value=scratch.parent):
            self.assertIsNone(self.beacon.p_project_dir(scratch))

    def test_the_chain_falls_through_to_the_path(self):
        # PROV-06's own worked example: `/tmp` renders as `/tmp`, not `tmp`.
        # Separators are normalized because the fallback is `str(cwd)`, which
        # a Windows runner renders with backslashes.
        with mock.patch.object(self.beacon, "p_git_remote", return_value=None), \
             mock.patch.object(self.beacon, "p_tack_slug", return_value=None):
            state = self.beacon.resolve(Path("/tmp"))
        self.assertEqual(state["project"].replace("\\", "/"), "/tmp")
        self.assertEqual(state["project_provider"], "pwd")

    def test_the_system_temp_dir_is_not_a_project(self):
        # macOS resolves `$TMPDIR` to a path ending in `/T`, so naming the bare
        # directory painted a session that had wandered there as project "T".
        tmpdir = Path("/private/var/folders/xm/w8qj7c7521x2w0dkkpl8b9zm0000gp/T")
        with mock.patch.object(self.beacon, "p_git_remote", return_value=None), \
             mock.patch.object(self.beacon, "p_tack_slug", return_value=None):
            state = self.beacon.resolve(tmpdir)
        self.assertEqual(state["project"], str(tmpdir))


class ProjectFromTackRepoLabel(BeaconTest):
    """PROV-01's tack tier: the shortest label unique among the repos tack
    knows. SessionStart asks once and anchors it, so the per-hook render reads
    state instead of starting tack."""

    def _root(self, *parts) -> Path:
        d = Path(self._tmp.name).joinpath("home", *parts)
        d.mkdir(parents=True, exist_ok=True)
        (d / ".git").mkdir(exist_ok=True)
        return d

    def _home(self, root: Path):
        return mock.patch("pathlib.Path.home", return_value=root.parent)

    def test_the_anchored_slug_names_the_project(self):
        root = self._root("web")
        self.beacon.write_state("anchor.cwd", str(root))
        self.beacon.write_state("anchor.slug", "acme/web")
        with self._home(root):
            state = self.beacon.resolve(root)
        self.assertEqual(state["project"], "acme/web")
        self.assertEqual(state["project_provider"], "tack")
        self.beacon._tack_repo_label.assert_not_called()

    def test_an_anchor_without_a_slug_falls_to_the_remote_without_asking_tack(self):
        root = self._root("widget")
        self.beacon.write_state("anchor.cwd", str(root))
        with self._home(root):
            state = self.beacon.resolve(root)
        self.assertEqual(state["project_provider"], "git-remote")
        self.beacon._tack_repo_label.assert_not_called()

    def test_a_project_other_than_the_anchor_asks_tack(self):
        home = self._root("widget")
        other = self._root("web")
        self.beacon.write_state("anchor.cwd", str(home))
        self.beacon._tack_repo_label.return_value = "acme/web"
        with self._home(other):
            self.assertEqual(self.beacon.p_tack_slug(other), "acme/web")
        self.beacon._tack_repo_label.assert_called_once_with(other.resolve())

    def test_session_start_anchors_the_slug(self):
        root = self._root("web")
        self.beacon._tack_repo_label.return_value = "acme/web"
        with self._home(root), \
             mock.patch.object(self.beacon, "_publish_links"), \
             mock.patch.object(self.beacon, "_discover_icon_at", return_value=None):
            self.beacon._publish_anchor(root)
        self.assertEqual(self.beacon.read_state("anchor.slug"), "acme/web")
        self.assertEqual(self.beacon.read_state("anchor.project"), "acme/web")

    def test_session_start_clears_a_prior_tenants_slug(self):
        root = self._root("widget")
        self.beacon.write_state("anchor.slug", "acme/web")
        with self._home(root), \
             mock.patch.object(self.beacon, "_publish_links"), \
             mock.patch.object(self.beacon, "_discover_icon_at", return_value=None):
            self.beacon._publish_anchor(root)
        self.assertIsNone(self.beacon.read_state("anchor.slug"))
        self.assertEqual(self.beacon.read_state("anchor.project"), "acme/widget")

    def _label(self, run=None, which=True):
        with mock.patch.object(self.beacon, "_which", return_value=which), \
             mock.patch.object(self.beacon.subprocess, "run", side_effect=run) as ran, \
             mock.patch.object(self.beacon, "log_error") as logged:
            label = self.real_tack_repo_label(Path("/work/web"))
        return label, ran, logged

    def test_the_label_is_read_from_tack_json(self):
        out = subprocess.CompletedProcess(
            [], 0, stdout='{"key": "example.com/acme/web", "label": "acme/web"}')
        label, ran, _ = self._label(run=lambda *a, **k: out)
        self.assertEqual(label, "acme/web")
        self.assertEqual(ran.call_args.args[0],
                         ["tack", "repo", "label", str(Path("/work/web")), "--json"])

    def test_no_tack_runs_nothing(self):
        label, ran, _ = self._label(which=False)
        self.assertIsNone(label)
        ran.assert_not_called()

    def test_a_repo_without_an_origin_is_an_answer_not_an_error(self):
        out = subprocess.CompletedProcess([], 1, stdout="", stderr="No git repo with an origin remote")
        label, _, logged = self._label(run=lambda *a, **k: out)
        self.assertIsNone(label)
        logged.assert_not_called()

    def test_a_tack_that_hangs_is_logged(self):
        def hang(*a, **k):
            raise subprocess.TimeoutExpired(a[0], 2)
        label, _, logged = self._label(run=hang)
        self.assertIsNone(label)
        self.assertEqual(logged.call_args.args[0], "tack.repo-label")


class CompactionIsNotAFreshStart(BeaconTest):
    """HOOK-08: the anchor is the cwd Claude was *invoked* with. Claude Code
    re-fires SessionStart with `source` of `compact` (context rebuilt in place)
    and `fork` (a new id for the conversation already in the pane) — neither
    begins a session, and by then the payload carries wherever the agent has
    navigated, so adopting it repins the session onto a directory the work
    merely passed through."""

    def setUp(self):
        super().setUp()
        self.chip_cwds: list[str] = []
        p = mock.patch.object(
            self.beacon, "_publish_links",
            side_effect=lambda cwd: self.chip_cwds.append(str(cwd).replace("\\", "/")),
        )
        p.start()
        self.addCleanup(p.stop)

    def _fire(self, source: str, cwd: str):
        args = mock.Mock(event="SessionStart")
        payload = {"cwd": cwd, "source": source}
        with mock.patch.object(sys, "stdin", io.StringIO(json.dumps(payload))):
            self.beacon.cmd_hook(args)

    def _anchor(self) -> str:
        return (self.beacon.read_state("anchor.cwd") or "").replace("\\", "/")

    def test_compaction_keeps_the_startup_anchor(self):
        self._fire("startup", "/work/acme/widget")
        self._fire("compact", "/private/var/folders/xm/abc/T")
        self.assertEqual(self._anchor(), "/work/acme/widget")

    def test_a_fork_keeps_the_startup_anchor(self):
        self._fire("startup", "/work/acme/widget")
        self._fire("fork", "/private/var/folders/xm/abc/T")
        self.assertEqual(self._anchor(), "/work/acme/widget")

    def test_compaction_keeps_the_pinned_label(self):
        self._fire("startup", "/work/acme/widget")
        self.beacon.write_state("override.task", "shipping the release")
        self._fire("compact", "/work/acme/widget")
        self.assertEqual(self.beacon.read_state("override.task"), "shipping the release")

    def test_compaction_keeps_the_acquisition_window(self):
        self._fire("startup", "/work/acme/widget")
        started = self.beacon.read_state("session_started_at")
        self.beacon.write_state("deliverables", json.dumps([{"ref": "#4"}]))
        self._fire("compact", "/work/acme/widget")
        self.assertEqual(self.beacon.read_state("session_started_at"), started)
        self.assertIsNotNone(self.beacon.read_state("deliverables"))

    def test_compaction_still_refreshes_the_chips(self):
        self._fire("startup", "/work/acme/widget")
        self.chip_cwds.clear()
        self._fire("compact", "/private/var/folders/xm/abc/T")
        self.assertEqual(self.chip_cwds, ["/work/acme/widget"])

    def test_a_fresh_start_still_reanchors(self):
        self._fire("startup", "/work/acme/widget")
        self._fire("clear", "/work/acme/other")
        self.assertEqual(self._anchor(), "/work/acme/other")

    def test_compaction_before_any_anchor_still_anchors(self):
        # A pane whose first beacon-visible event is a compaction has no anchor
        # to keep, so the payload cwd is the only navigational signal there is.
        self._fire("compact", "/work/acme/widget")
        self.assertEqual(self._anchor(), "/work/acme/widget")


class ANestedSessionDoesNotTakeThePane(BeaconTest):
    """HOOK-12: state keys on the pane GUID (§6.2), which a `claude` spawned
    from inside a live session inherits through ITERM_SESSION_ID. Its
    SessionStart must not wipe the host's signals or repin the host's anchor."""

    PANE = "w0t0p0:PANE-GUID"
    HOST = "host-session-id"
    GUEST = "guest-session-id"

    def setUp(self):
        super().setUp()
        os.environ["ITERM_SESSION_ID"] = self.PANE
        self.addCleanup(os.environ.pop, "CLAUDE_CODE_SESSION_ID", None)
        chips = mock.patch.object(self.beacon, "_publish_links")
        chips.start()
        self.addCleanup(chips.stop)
        # Real directories: the anchor cwd is resolved through git, and a path
        # that does not exist raises there.
        self.host_cwd = self.data_dir / "host"
        self.guest_cwd = self.data_dir / "guest"
        self.other_cwd = self.data_dir / "other"
        for d in (self.host_cwd, self.guest_cwd, self.other_cwd):
            d.mkdir()

    def _fire(self, event: str, payload: dict):
        # Each hook is its own process in production, so it starts from the
        # pane id the shell exported — undo any re-key the last one made.
        os.environ["ITERM_SESSION_ID"] = self.PANE
        args = mock.Mock(event=event, type=None)
        with mock.patch.object(sys, "stdin", io.StringIO(json.dumps(payload))):
            self.beacon.cmd_hook(args)

    def _host(self, field: str):
        return self.beacon._read_state_for(self.beacon._hash_seed("PANE-GUID"), field)

    def _guest(self, field: str):
        seed = f"claude-session:{self.GUEST}"
        return self.beacon._read_state_for(self.beacon._hash_seed(seed), field)

    def _start(self, sid: str, cwd, source: str = "startup"):
        self._fire("SessionStart", {"cwd": str(cwd), "source": source, "session_id": sid})

    def _start_host(self):
        self._start(self.HOST, self.host_cwd)

    def _start_guest(self):
        self._start(self.GUEST, self.guest_cwd)

    def test_guest_leaves_the_host_anchor_alone(self):
        self._start_host()
        self._start_guest()
        self.assertEqual(self._host("anchor.cwd"), str(self.host_cwd))
        self.assertEqual(self._host("claude_session_id"), self.HOST)

    def test_guest_gets_its_own_bucket(self):
        self._start_host()
        self._start_guest()
        self.assertEqual(self._guest("claude_session_id"), self.GUEST)
        self.assertEqual(self._guest("guest_of"), "PANE-GUID")

    def test_guest_does_not_wipe_the_host_signals(self):
        self._start_host()
        self.beacon.write_state("override.task", "shipping the release")
        self._start_guest()
        self.assertEqual(self._host("override.task"), "shipping the release")

    def test_the_guests_later_hooks_follow_it(self):
        self._start_host()
        self._fire("UserPromptSubmit", {"prompt": "go", "session_id": self.HOST})
        self._start_guest()
        self._fire("Stop", {"session_id": self.GUEST})
        self.assertEqual(self._host("activity"), "working")
        self.assertEqual(self._guest("activity"), "idle")

    def test_guest_records_no_focus_handle(self):
        # FOCUS-02: it owns no pane, so there is nothing for the dashboard to
        # raise — and the host's handle must survive its visit.
        self._start_host()
        self._start_guest()
        self.assertEqual(self._host("iterm_session_id"), "PANE-GUID")
        self.assertIsNone(self._guest("iterm_session_id"))

    def test_guest_leaves_the_host_engagement_marker(self):
        self._start_host()
        self._start_guest()
        self._fire("SessionEnd", {"reason": "other", "session_id": self.GUEST})
        os.environ["ITERM_SESSION_ID"] = self.PANE
        marker = self.beacon._engagement_marker_path()
        self.assertTrue(marker.exists())

    def test_clear_is_the_incumbent_restarting(self):
        # `/clear` leaves the marker down (HOOK-09 skips disengagement) and
        # arrives with a new session id — a guest's shape exactly, so the
        # source is what separates them.
        self._start_host()
        self._start("cleared-id", self.other_cwd, "clear")
        self.assertEqual(self._host("anchor.cwd"), str(self.other_cwd))
        self.assertEqual(self._host("claude_session_id"), "cleared-id")

    def test_a_disengaged_pane_is_free(self):
        self._start_host()
        self._fire("SessionEnd", {"reason": "other", "session_id": self.HOST})
        self._start("next-tenant", self.other_cwd)
        self.assertEqual(self._host("anchor.cwd"), str(self.other_cwd))
        self.assertEqual(self._host("claude_session_id"), "next-tenant")

    def test_the_first_session_in_a_pane_owns_it(self):
        self._start_host()
        self.assertEqual(self._host("anchor.cwd"), str(self.host_cwd))
        self.assertIsNone(self._host("guest_of"))

    def _pane_writes(self, run, own_tty: bool) -> list[tuple]:
        """The beacon-iterm invocations `run()` makes through the real `_cli`,
        with whether this process has a terminal of its own pinned."""
        writes = []
        real_run = subprocess.run
        iterm = ["python3", str(self.beacon.BEACON_ITERM)]

        def fake_run(cmd, *a, **k):
            if list(cmd[:2]) == iterm:
                writes.append(tuple(cmd[2:]))
                return subprocess.CompletedProcess(cmd, 0, stdout=b"", stderr=b"")
            return real_run(cmd, *a, **k)
        with mock.patch.object(self.beacon, "_cli", side_effect=self.real_cli), \
                mock.patch.object(self.beacon, "_has_own_tty", return_value=own_tty), \
                mock.patch("subprocess.run", side_effect=fake_run):
            run()
        return writes

    def _guest_turn(self):
        self._start_guest()
        self._fire("UserPromptSubmit", {"prompt": "say hi", "session_id": self.GUEST})
        self._fire("Stop", {"session_id": self.GUEST})
        self._fire("SessionEnd", {"reason": "other", "session_id": self.GUEST})

    def test_a_guest_without_a_terminal_writes_nothing_to_the_pane(self):
        # #72: its writes would reach the pane only through the ancestor
        # fallback, which is the host's terminal, and the host's diff gate
        # would never repaint what they overwrote.
        self._start_host()
        writes = self._pane_writes(self._guest_turn, own_tty=False)
        self.assertEqual(writes, [])

    def test_a_guest_with_its_own_terminal_still_paints(self):
        # A real session in a pane whose last session died without a SessionEnd
        # reads as a guest, and the pane is its own to paint.
        self._start_host()
        writes = self._pane_writes(self._guest_turn, own_tty=True)
        self.assertIn("uservar-batch", [w[0] for w in writes])

    def test_a_guest_with_its_own_terminal_paints_from_its_bash_tool(self):
        # The terminal is decided at SessionStart: a `beacon set task` from the
        # session's Bash tool has none, and still serves the session's own pane.
        self._start_host()
        self._pane_writes(self._start_guest, own_tty=True)
        os.environ["CLAUDE_CODE_SESSION_ID"] = self.GUEST

        def set_task():
            self.beacon.cmd_set(mock.Mock(field="task", value=["ship it"]))
        writes = self._pane_writes(set_task, own_tty=False)
        self.assertIn("uservar", [w[0] for w in writes])

    def test_a_guest_resumed_in_a_pane_of_its_own_paints_again(self):
        # Run first from the host's Bash tool, then resumed interactively: the
        # terminal is decided again at the resume's SessionStart.
        self._start_host()
        self._pane_writes(self._start_guest, own_tty=False)
        self._pane_writes(lambda: self._start(self.GUEST, self.guest_cwd, source="resume"),
                          own_tty=True)
        os.environ["CLAUDE_CODE_SESSION_ID"] = self.GUEST

        def set_task():
            self.beacon.cmd_set(mock.Mock(field="task", value=["ship it"]))
        writes = self._pane_writes(set_task, own_tty=False)
        self.assertIn("uservar", [w[0] for w in writes])

    def test_the_host_paints_without_a_terminal_of_its_own(self):
        def host_turn():
            self._start_host()
            self._fire("UserPromptSubmit", {"prompt": "go", "session_id": self.HOST})
            self._fire("Stop", {"session_id": self.HOST})
        writes = self._pane_writes(host_turn, own_tty=False)
        self.assertIn("uservar-batch", [w[0] for w in writes])
        self.assertIn("tab-color", [w[0] for w in writes])


class LatestTurn(BeaconTest):
    """WIP-11: latest_turn is auto-derived at hook time from observable events
    — the submitted prompt (human) and the last assistant text (agent) — with
    no agent cooperation, and cleared on a fresh start."""

    def _fire(self, event: str, payload: dict):
        args = mock.Mock(event=event, type=None)
        with mock.patch.object(sys, "stdin", io.StringIO(json.dumps(payload))):
            self.beacon.cmd_hook(args)

    def _turn(self):
        raw = self.beacon.read_state("latest_turn")
        return json.loads(raw) if raw else None

    def test_user_prompt_records_human_turn(self):
        self._fire("UserPromptSubmit", {"prompt": "fix the flaky test"})
        t = self._turn()
        self.assertEqual(t["role"], "human")
        self.assertEqual(t["text"], "fix the flaky test")
        self.assertIn("at", t)

    def test_stop_records_agent_turn_from_transcript(self):
        with mock.patch.object(self.beacon, "_publish_links"), \
                mock.patch.object(self.beacon, "_last_assistant_text",
                                  return_value="Done — all green."):
            self._fire("Stop", {})
        t = self._turn()
        self.assertEqual(t["role"], "agent")
        self.assertEqual(t["text"], "Done — all green.")

    def test_empty_turn_leaves_prior_value(self):
        # A pure tool-use turn yields no assistant text; the prior turn stands
        # rather than the signal blanking.
        self._fire("UserPromptSubmit", {"prompt": "go"})
        with mock.patch.object(self.beacon, "_publish_links"), \
                mock.patch.object(self.beacon, "_last_assistant_text", return_value=None):
            self._fire("Stop", {})
        self.assertEqual(self._turn()["text"], "go")

    def test_synthetic_prompt_leaves_prior_turn(self):
        # Any leading angle-bracket tag is a harness wrapper (a finished
        # background task waking the agent, a system reminder, or a wrapper
        # added later) — not a human turn, so it must not clobber the latest
        # turn with its raw tag; the prior turn stands.
        for wrapper in (
            "<task-notification>\nBackground task done</task-notification>",
            "<system-reminder>some injected note</system-reminder>",
            "<future-harness-tag>whatever</future-harness-tag>",
        ):
            with self.subTest(wrapper=wrapper):
                self._fire("UserPromptSubmit", {"prompt": "deploy the service"})
                self._fire("UserPromptSubmit", {"prompt": wrapper})
                t = self._turn()
                self.assertEqual(t["role"], "human")
                self.assertEqual(t["text"], "deploy the service")

    def test_real_prompt_is_not_treated_as_synthetic(self):
        # The skip must not swallow genuine turns: prose and /slash-commands
        # (which reach the hook as plain "/cmd" text) are real human turns and
        # still register.
        for prompt in ("fix the flaky test", "/commit the changes"):
            with self.subTest(prompt=prompt):
                self._fire("UserPromptSubmit", {"prompt": prompt})
                self.assertEqual(self._turn()["text"], prompt)

    def test_synthetic_prompt_still_resumes_working(self):
        # Skipping the turn write doesn't skip the status flip: the session is
        # resuming work, so the signal goes back to working.
        self._fire("UserPromptSubmit", {"prompt": "<task-notification>done</task-notification>"})
        self.assertEqual(self.beacon.read_state("activity"), "working")

    def test_fresh_start_clears_latest_turn(self):
        self.beacon.write_state("latest_turn", json.dumps(
            {"role": "agent", "text": "stale", "at": "x"}))
        with mock.patch.object(self.beacon, "_publish_links"):
            self._fire("SessionStart", {"cwd": "/work/acme/widget", "source": "startup"})
        self.assertIsNone(self.beacon.read_state("latest_turn"))

    def test_stop_stores_full_turn_alongside_excerpt(self):
        # WIP-14: the full multi-line text is persisted for on-demand fetch,
        # while latest_turn keeps only the single-line excerpt (WIP-11).
        long_turn = "First line of the reply.\nSecond line with detail.\nThird."
        with mock.patch.object(self.beacon, "_publish_links"), \
                mock.patch.object(self.beacon, "_last_assistant_text",
                                  return_value=long_turn):
            self._fire("Stop", {})
        self.assertEqual(self._turn()["text"], "First line of the reply.")
        self.assertEqual(self.beacon.read_state("latest_turn_full"), long_turn)

    def test_fresh_start_clears_full_turn(self):
        self.beacon.write_state("latest_turn_full", "stale full text")
        with mock.patch.object(self.beacon, "_publish_links"):
            self._fire("SessionStart", {"cwd": "/work/acme/widget", "source": "startup"})
        self.assertIsNone(self.beacon.read_state("latest_turn_full"))


class ExcerptHelper(BeaconTest):
    """_excerpt: the single-line, payload-bounded turn excerpt (WIP-11).
    Display truncation is the dashboard's job, so this only normalizes text."""

    def test_first_nonempty_line(self):
        self.assertEqual(self.beacon._excerpt("\n\nfirst line\nsecond"), "first line")

    def test_strips_leading_markdown_markers(self):
        self.assertEqual(self.beacon._excerpt("## Heading here"), "Heading here")
        self.assertEqual(self.beacon._excerpt("- a bullet"), "a bullet")
        self.assertEqual(self.beacon._excerpt("> quoted"), "quoted")
        self.assertEqual(self.beacon._excerpt("1. step one"), "step one")

    def test_collapses_whitespace_and_caps_length(self):
        out = self.beacon._excerpt("word  \t " * 100)
        self.assertLessEqual(len(out), self.beacon.TURN_EXCERPT_MAX)
        self.assertNotIn("  ", out)

    def test_empty_for_blank_input(self):
        self.assertEqual(self.beacon._excerpt(""), "")
        self.assertEqual(self.beacon._excerpt(None), "")
        self.assertEqual(self.beacon._excerpt("   \n  "), "")

    def test_last_assistant_text_found_in_large_transcript_tail(self):
        # A transcript larger than the tail window: the newest assistant reply
        # sits at EOF and is still found, proving the bounded tail read.
        tpath = self.data_dir / "transcript.jsonl"
        filler = json.dumps({"type": "user", "message": {"content": "x" * 1000}})
        lines = [filler] * 100  # ~100 KB, exceeds _TRANSCRIPT_TAIL_BYTES
        lines.append(json.dumps({"type": "assistant",
                                 "message": {"content": [{"type": "text", "text": "newest reply"}]}}))
        tpath.write_text("\n".join(lines) + "\n")
        self.beacon.write_state("transcript_path", str(tpath))
        self.assertEqual(self.beacon._last_assistant_text(), "newest reply")


class FullTurnHelper(BeaconTest):
    """_full_turn (WIP-14): the multi-line, generously-bounded companion to the
    single-line _excerpt — line breaks kept, blank runs collapsed, length capped."""

    def test_keeps_line_breaks(self):
        self.assertEqual(self.beacon._full_turn("a\nb\nc"), "a\nb\nc")

    def test_collapses_blank_runs_and_trims(self):
        self.assertEqual(self.beacon._full_turn("\n\nfirst\n\n\nsecond\n\n"),
                         "first\n\nsecond")

    def test_caps_length_with_ellipsis(self):
        out = self.beacon._full_turn("x" * (self.beacon.FULL_TURN_MAX + 500))
        self.assertEqual(len(out), self.beacon.FULL_TURN_MAX)
        self.assertTrue(out.endswith("…"))

    def test_empty_for_blank_input(self):
        self.assertEqual(self.beacon._full_turn(""), "")
        self.assertEqual(self.beacon._full_turn(None), "")
        self.assertEqual(self.beacon._full_turn("   \n  "), "")


class PlainShellCommandsOnlyWriteState(BeaconTest):
    """§6.5: a command typed in a plain shell writes the shell's state and
    paints nothing; the shell draws it at its next prompt, in whatever terminal
    it runs in. A Claude session's commands still render through the adapter."""

    def setUp(self):
        super().setUp()
        os.environ.pop("CLAUDE_CODE_SESSION_ID", None)
        self.addCleanup(os.environ.__setitem__, "CLAUDE_CODE_SESSION_ID", "test-claude-session")
        tty = mock.patch.object(self.beacon, "_tty_name", return_value="/dev/ttys042")
        tty.start()
        self.addCleanup(tty.stop)

    def test_pause_writes_the_mode_and_paints_nothing(self):
        self.beacon.cmd_pause(mock.Mock(note=["lunch"], clear_screen=False))
        self.assertEqual(self.beacon.read_mode(), ("pause", "lunch"))
        self.assertEqual(self.cli_calls, [])
        self.assertIsNone(self.beacon.read_state("resolved"))

    def test_clear_drops_the_state_and_paints_nothing(self):
        self.beacon.cmd_set(mock.Mock(field="task", value=["tidy"]))
        self.beacon.cmd_pause(mock.Mock(note=[], clear_screen=False))
        self.beacon.cmd_clear(mock.Mock(field=None))
        self.assertIsNone(self.beacon.read_state("override.task"))
        self.assertEqual(self.beacon.read_mode()[0], self.beacon.DEV_MODE)
        self.assertEqual(self.cli_calls, [])

    def test_a_note_is_stored_as_text_the_shell_can_print(self):
        # The shell reads the file without a JSON parser, so non-ASCII stays
        # as written rather than \u-escaped.
        self.beacon.cmd_pause(mock.Mock(note=["café", "🚧"], clear_screen=False))
        raw = self.beacon._state_path("mode").read_text(encoding="utf-8")
        self.assertIn('"note": "café 🚧"', raw)


class SessionStartRecordsTheOpeningProfile(BeaconTest):
    """TITLE-04: disengagement switches the pane back to the profile it opened
    with, which iTerm2 exports to the pane as ITERM_PROFILE."""

    def _start(self):
        payload = {"session_id": "sess-R", "cwd": "/work/widget", "source": "startup"}
        with mock.patch.object(self.beacon, "_publish_links", side_effect=lambda cwd: None), \
                mock.patch.object(sys, "stdin", io.StringIO(json.dumps(payload))):
            self.beacon.cmd_hook(mock.Mock(event="SessionStart"))

    def test_the_pane_profile_is_recorded(self):
        with mock.patch.dict(os.environ, {"ITERM_PROFILE": "Solarized"}):
            self._start()
        self.assertEqual(self.beacon.read_state("iterm_profile"), "Solarized")

    def test_beacon_itself_is_never_the_handback(self):
        # With rich tabs `beacon` is the default profile, and switching to it
        # would hand nothing back.
        with mock.patch.dict(os.environ, {"ITERM_PROFILE": "beacon"}):
            self._start()
        self.assertIsNone(self.beacon.read_state("iterm_profile"))


class ShellInitCarriesTheModes(unittest.TestCase):
    """CMD-27: the shell draws each mode from the block shell-init prints, so
    the block is MODE_SPECS itself and the ribbon text is the status panel's."""

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.beacon = _load_beacon(Path(self._tmp.name))

    def _block(self) -> str:
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            self.beacon.cmd_shell_init(None)
        return buf.getvalue()

    def test_every_mode_is_in_the_block(self):
        block = self._block()
        for mode, spec in self.beacon.MODE_SPECS.items():
            with self.subTest(mode=mode):
                self.assertIn(f"_BEACON_MODES[{mode}.label]={shlex.quote(spec['label'])}\n", block)
                self.assertIn(f"_BEACON_MODES[{mode}.glyph]={shlex.quote(spec['glyph'])}\n", block)
                if spec.get("band"):
                    self.assertIn(f"_BEACON_MODES[{mode}.band]="
                                  f"{shlex.quote(self.beacon._sgr_rgb(spec['band']))}\n", block)
                else:
                    self.assertNotIn(f"[{mode}.band]", block)

    def test_the_sweeps_look_is_keyed_by_its_writer(self):
        look = self.beacon._mode_spec("pause", self.beacon.PARKED_BY)
        self.assertIn(f"_BEACON_MODES[pause.{self.beacon.PARKED_BY}.glyph]="
                      f"{shlex.quote(look['glyph'])}\n", self._block())

    def test_the_auto_resume_modes_are_in_the_block(self):
        self.assertIn(f"_BEACON_AUTO_RESUME=({' '.join(sorted(self.beacon.AUTO_RESUME_MODES))})",
                      self._block())

    def test_the_ribbon_text_is_the_status_panels(self):
        module = (REPO_ROOT / "hooks" / "status-panel.tsx").read_text(encoding="utf-8")
        self.assertIn(f"const RIBBON_TEXT = '{self.beacon.RIBBON_TEXT}'", module)

    def test_the_block_sources_in_zsh(self):
        if not shutil.which("zsh"):
            self.skipTest("zsh is not installed")
        r = subprocess.run(["zsh", "-f", "-c", 'source /dev/stdin; '
                            'print -r -- "${_BEACON_MODES[pause.label]} ${#_BEACON_AUTO_RESUME}"'],
                           input=self._block(), capture_output=True, text=True, check=True)
        self.assertEqual(r.stdout.strip(), f"{self.beacon.MODE_SPECS['pause']['label']} 1")


class SessionEndDisengages(BeaconTest):
    """HOOK-09: when a session ends, the pane is no longer managed, so the
    plugin disengages (BADGE-14) — blanks the badge user vars, reverts color,
    and removes the engagement marker — instead of leaving a stale badge on the
    pane after the user exits. Reasons that aren't a real exit of this pane
    (`clear`, `resume`) are skipped so the badge survives the handoff."""

    def _fire(self, payload: dict):
        args = mock.Mock(event="SessionEnd")
        with mock.patch.object(sys, "stdin", io.StringIO(json.dumps(payload))):
            self.beacon.cmd_hook(args)

    def _engaged(self) -> bool:
        return self.beacon._engagement_marker_path().exists()

    def test_exit_disengages_the_pane(self):
        self.beacon.render()  # engage: places the marker, paints the badge
        self.assertTrue(self._engaged())
        self.cli_calls.clear()
        self._fire({"reason": "other"})
        self.assertFalse(self._engaged(), "Exit must remove the engagement marker")
        self.assertIn(
            ("uservar", "beacon_project", ""), self.cli_calls,
            "Exit must blank the badge text",
        )
        self.assertIn(("clear",), self.cli_calls, "Exit must revert badge/tab color")
        self.assertIsNone(self.beacon.read_state("resolved"))

    def test_clear_reason_keeps_engagement(self):
        # `/clear` ends the session with reason=clear but a fresh SessionStart
        # re-engages the same pane immediately — disengaging would just flicker.
        self.beacon.render()
        self.cli_calls.clear()
        self._fire({"reason": "clear"})
        self.assertTrue(self._engaged(), "`clear` reason must not disengage the pane")

    def test_resume_reason_keeps_engagement(self):
        self.beacon.render()
        self.cli_calls.clear()
        self._fire({"reason": "resume"})
        self.assertTrue(self._engaged(), "`resume` reason must not disengage the pane")

    def test_exit_switches_the_pane_back_to_the_profile_it_opened_with(self):
        # TITLE-04: the `beacon` profile refuses terminal-set titles, and iTerm2
        # drops such a title before any variable a name could read, so a pane
        # left on it could never show the shell's title again. The profile
        # SessionStart recorded is the handback.
        with mock.patch.dict(os.environ, {"ITERM_SESSION_ID": "w0t0p0:ABC-123"}):
            self.beacon.write_state("iterm_profile", "Default")
            self.beacon.render()
            self.cli_calls.clear()
            self._fire({"reason": "other"})
        self.assertIn(("set-profile", "Default"), self.cli_calls)
        self.assertIsNone(self.beacon.read_state("iterm_profile"))

    def test_exit_names_the_pane_after_the_terminal_set_title(self):
        # iTerm2 switches profile with `preservingName`, so a pane switched back
        # but not renamed keeps TITLE_FORMAT, blank once disengage blanks its
        # vars. The handback name reads the shell's title live, so it doesn't
        # matter whether the shell's next prompt lands before or after it.
        for profile in ("Default", None):
            with self.subTest(profile=profile), \
                    mock.patch.dict(os.environ, {"ITERM_SESSION_ID": "w0t0p0:ABC-123"}):
                if profile:
                    self.beacon.write_state("iterm_profile", profile)
                self.beacon.render()
                self.cli_calls.clear()
                self._fire({"reason": "other"})
                self.assertIn(("set-name", "w0t0p0:ABC-123", self.beacon.INTERACTIVE_TITLE_FORMAT),
                              self.cli_calls)
        fmt = self.beacon.INTERACTIVE_TITLE_FORMAT
        self.assertIn("terminalWindowName?", fmt)
        self.assertIn(": terminalWindowName?", fmt, "the title, when the terminal set one")
        self.assertIn("? path :", fmt, "never empty: the directory before any title")

    def test_exit_with_no_recorded_profile_names_the_pane_by_its_directory(self):
        # A session that started before the record existed: the name falls to
        # the directory iTerm2 tracks itself, never to a template whose vars
        # disengage is about to blank — the tab would render empty.
        with mock.patch.dict(os.environ, {"ITERM_SESSION_ID": "w0t0p0:ABC-123"}):
            self.beacon.render()
            self.cli_calls.clear()
            self._fire({"reason": "other"})
        self.assertIn(("set-name", "w0t0p0:ABC-123", self.beacon.INTERACTIVE_TITLE_FORMAT),
                      self.cli_calls)
        self.assertEqual([c for c in self.cli_calls if c[0] == "set-profile"], [])

    def test_handback_precedes_blanking_the_title_vars(self):
        # Ordering is the difference between a benign interrupted disengage and a
        # permanently blank tab. `_cli` swallows failures, so a handback emitted
        # after the blanking has no retry: the pane keeps the managed template
        # with nothing to interpolate for the rest of its life. Blanking last
        # degrades to a stale label instead. Observed in the wild as a live pane
        # reading `name = <b></b>` with beacon_project already empty.
        name = ("set-name", "w0t0p0:ABC-123", self.beacon.INTERACTIVE_TITLE_FORMAT)
        for profile, handback in (("Default", name), (None, name)):
            with self.subTest(profile=profile):
                with mock.patch.dict(os.environ, {"ITERM_SESSION_ID": "w0t0p0:ABC-123"}):
                    if profile:
                        self.beacon.write_state("iterm_profile", profile)
                    self.beacon.render()
                    self.cli_calls.clear()
                    self._fire({"reason": "other"})
                at = self.cli_calls.index(handback)
                for var in ("beacon_project", "beacon_task_nl", "beacon_title_prefix"):
                    self.assertGreater(
                        self.cli_calls.index(("uservar", var, "")), at,
                        f"{var} must be blanked after the handback, not before",
                    )

    def test_absent_reason_disengages(self):
        # A SessionEnd with no `reason` key collapses to "" via the `or ""`
        # guard, which is not in the skip set — an ambiguous end is treated as
        # a real exit and the pane disengages (the safe direction).
        self.beacon.render()
        self.assertTrue(self._engaged())
        self._fire({})
        self.assertFalse(self._engaged(), "An end with no reason must disengage")


class BadgePinnedToAnchor(BeaconTest):
    """BADGE-02: the badge project follows the SessionStart anchor, not Claude's
    live subprocess cwd. The landmine this guards against: render()
    re-resolving project from `Path.cwd()` so a mid-turn `cd` repaints the
    badge with another directory."""

    def setUp(self):
        super().setUp()
        self._home = tempfile.TemporaryDirectory()
        home = Path(self._home.name).resolve()
        self.addCleanup(self._home.cleanup)
        home_patcher = mock.patch.dict(os.environ, {"HOME": str(home)})
        home_patcher.start()
        self.addCleanup(home_patcher.stop)
        self.anchor_dir = home / "acme-widget"
        self.live_dir = home / "other-project"
        for d in (self.anchor_dir, self.live_dir):
            (d / ".git").mkdir(parents=True)
        self.beacon.write_state("anchor.cwd", str(self.anchor_dir))
        self.beacon.write_state("activity", "working")

    def test_a_mid_turn_cd_leaves_the_tab_on_the_anchor(self):
        prev = os.getcwd()
        os.chdir(self.live_dir)
        self.addCleanup(os.chdir, prev)
        self.beacon.render()
        self.assertEqual(
            _uservar_emits(self.cli_calls, "beacon_project"),
            [("uservar", "beacon_project", "acme/widget")])
        self.assertEqual(_uservar_emits(self.cli_calls, "beacon_task"), [],
                         "the directory the agent moved into reaches no label")


class EmptyItermIdIsolatesSessions(BeaconTest):
    """When ITERM_SESSION_ID is unavailable (session launched outside an
    iTerm-integrated shell — auto-spawned tab, `claude --resume`, a non-iTerm
    terminal), session_hash() must still give each Claude session its own state
    bucket. Without isolation every such session collapses onto sha1("default")
    and they cross-wire: the last writer's project/url paints all of them."""

    def setUp(self):
        super().setUp()
        # _publish_anchor → _publish_links would otherwise shell out to git.
        p = mock.patch.object(self.beacon, "_publish_links", side_effect=lambda cwd: None)
        p.start()
        self.addCleanup(p.stop)

    def _fire_start_with_empty_id(self, session_id: str, cwd: str):
        # Each real hook is a fresh process whose env carries an empty
        # ITERM_SESSION_ID; reset before every fire to mirror that.
        os.environ["ITERM_SESSION_ID"] = ""
        args = mock.Mock(event="SessionStart")
        payload = {"session_id": session_id, "cwd": cwd, "source": "startup"}
        with mock.patch.object(sys, "stdin", io.StringIO(json.dumps(payload))):
            self.beacon.cmd_hook(args)

    def test_distinct_claude_sessions_do_not_share_bucket(self):
        self._fire_start_with_empty_id("sess-A", "/work/acme-widget")
        self._fire_start_with_empty_id("sess-B", "/work/beacon")
        anchors = sorted(
            p.read_text().replace("\\", "/") for p in self.beacon.STATE_DIR.glob("*.anchor.cwd")
        )
        self.assertEqual(
            anchors, ["/work/acme-widget", "/work/beacon"],
            "empty ITERM_SESSION_ID must not collapse distinct Claude sessions "
            "onto one shared state bucket",
        )


class SessionSeedFallback(BeaconTest):
    """Without ITERM_SESSION_ID (non-iTerm terminal, any OS — Windows, plain
    Linux), session_hash() seeds from CLAUDE_CODE_SESSION_ID, which Claude Code
    sets in every in-session tool subprocess. That way a bare `beacon set` and
    the hooks that ran alongside it resolve to one bucket instead of colliding
    on the shared "default"."""

    def setUp(self):
        super().setUp()
        self._saved_env = {
            k: os.environ.get(k)
            for k in ("ITERM_SESSION_ID", "CLAUDE_CODE_SESSION_ID")
        }
        self.addCleanup(self._restore_env)

    def _restore_env(self):
        for k, v in self._saved_env.items():
            if v is None:
                os.environ.pop(k, None)
            else:
                os.environ[k] = v

    def test_claude_session_id_seeds_hash(self):
        os.environ.pop("ITERM_SESSION_ID", None)
        os.environ["CLAUDE_CODE_SESSION_ID"] = "sess-X"
        expected = self.beacon.hashlib.sha1(b"claude-session:sess-X").hexdigest()[:16]
        self.assertEqual(self.beacon.session_hash(), expected)

    def test_cli_and_hook_share_bucket(self):
        # The hook fires with an empty ITERM id and synthesizes the session key
        # from the payload's session_id; a later bare CLI call has only
        # CLAUDE_CODE_SESSION_ID in its env. Both must hash to the same bucket.
        os.environ["ITERM_SESSION_ID"] = ""
        os.environ["CLAUDE_CODE_SESSION_ID"] = "sess-Y"
        args = mock.Mock(event="SessionStart")
        payload = {"session_id": "sess-Y", "cwd": "/work/widget", "source": "startup"}
        with mock.patch.object(self.beacon, "_publish_links", side_effect=lambda cwd: None):
            with mock.patch.object(sys, "stdin", io.StringIO(json.dumps(payload))):
                self.beacon.cmd_hook(args)
        os.environ.pop("ITERM_SESSION_ID", None)
        cli_bucket = self.beacon.session_hash()
        anchor = self.beacon.STATE_DIR / f"{cli_bucket}.anchor.cwd"
        self.assertTrue(anchor.exists(), "CLI bucket must match the hook's bucket")
        self.assertEqual(anchor.read_text().replace("\\", "/"), "/work/widget")

    def test_tty_name_tolerates_missing_ttyname(self):
        # os.ttyname is absent on Windows; the lookup raises AttributeError.
        # create=True so the patch works on Windows too (where there's no attr
        # to replace) — that's the very platform this guard exists for.
        with mock.patch.object(self.beacon.os, "ttyname", create=True,
                               side_effect=AttributeError):
            self.assertIsNone(self.beacon._tty_name())

    def test_no_ids_falls_back_to_default(self):
        os.environ.pop("ITERM_SESSION_ID", None)
        os.environ.pop("CLAUDE_CODE_SESSION_ID", None)
        with mock.patch.object(self.beacon, "_tty_name", return_value=None):
            self.assertEqual(
                self.beacon.session_hash(),
                self.beacon.hashlib.sha1(b"default").hexdigest()[:16],
            )

    def test_a_plain_shell_keys_on_its_terminal_even_in_iterm2(self):
        # §6.5: a shell's session is its terminal device in every terminal, the
        # seed shell/beacon.zsh hashes ($TTY). The pane GUID would hand it the
        # bucket of whichever Claude last ran there.
        os.environ["ITERM_SESSION_ID"] = "w0t0p0:ABC-123"
        os.environ.pop("CLAUDE_CODE_SESSION_ID", None)
        with mock.patch.object(self.beacon, "_tty_name", return_value="/dev/ttys042"):
            self.assertEqual(self.beacon.session_hash(),
                             self.beacon.hashlib.sha1(b"/dev/ttys042").hexdigest()[:16])

    def test_a_claude_session_keeps_the_pane(self):
        os.environ["ITERM_SESSION_ID"] = "w0t0p0:ABC-123"
        os.environ["CLAUDE_CODE_SESSION_ID"] = "sess-Z"
        self.assertEqual(self.beacon.session_hash(),
                         self.beacon.hashlib.sha1(b"ABC-123").hexdigest()[:16])

    def test_the_terminal_is_found_on_any_standard_stream(self):
        # `… | beacon set task x`: stdin is a pipe, stdout still the terminal.
        def ttyname(fd):
            if fd != 1:
                raise OSError
            return "/dev/ttys007"
        with mock.patch.object(self.beacon.os, "ttyname", create=True,
                               side_effect=ttyname):
            self.assertEqual(self.beacon._tty_name(), "/dev/ttys007")

    def test_the_status_panel_asks_as_the_claude_session_it_names(self):
        # The hooks module's env may not carry the id; --session always does,
        # and without it the read would take the plain-shell path.
        os.environ["ITERM_SESSION_ID"] = "w0t0p0:ABC-123"
        os.environ.pop("CLAUDE_CODE_SESSION_ID", None)
        with mock.patch.object(self.beacon, "_status_panel_payload", return_value={}) as payload, \
                contextlib.redirect_stdout(io.StringIO()):
            self.beacon.cmd_status_panel(mock.Mock(session="sess-P", root="/src/acme"))
        payload.assert_called_once_with(asking="sess-P", root="/src/acme")
        self.assertEqual(os.environ.get("CLAUDE_CODE_SESSION_ID"), "sess-P")
        self.assertEqual(self.beacon.session_hash(),
                         self.beacon.hashlib.sha1(b"ABC-123").hexdigest()[:16])


class InstallGating(unittest.TestCase):
    """CMD-08: install always runs the terminal-agnostic steps (wrapper,
    completions) and runs the iTerm2 render-adapter steps only when iTerm2 is
    present. The serve service is opt-in (WIP-07), so install never installs
    it, and restarts one the user installed so it runs the new wrapper target."""

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.beacon = _load_beacon(Path(self._tmp.name))
        self.addCleanup(self._tmp.cleanup)
        returns = {
            "_install_cli_wrapper": Path("/tmp/beacon"),
            "_install_completions": None,
            "_retire_statusline": None,
            "_install_shell_source": None,
            "_service_install": True,
            "_restart_installed_service": None,
            "install_dynamic_profile": (True, "profile written"),
            "_sync_claude_status": None,
            # None = iTerm2 has never run 3.7.0, so the shadowing check that
            # follows the render doesn't apply and reaches no real prefs.
            "_shadowed_profiles": None,
        }
        self.mocks = {}
        for name, val in returns.items():
            p = mock.patch.object(self.beacon, name, return_value=val)
            self.mocks[name] = p.start()
            self.addCleanup(p.stop)
        # The layout step shells out to the real CLI, which reads this machine's
        # iTerm2 prefs and, with no terminal, queues a real write for the next
        # quit (CLI-22). Tests that exercise it stub it themselves.
        real_run = self.beacon.subprocess.run

        def no_real_layout(cmd, *a, **k):
            if "configure" in cmd:
                return subprocess.CompletedProcess(cmd, 0, stdout="", stderr="")
            return real_run(cmd, *a, **k)
        p = mock.patch.object(self.beacon.subprocess, "run", side_effect=no_real_layout)
        p.start()
        self.addCleanup(p.stop)

    def _run_install(self, dir=None, skip_layout=False):
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            self.beacon.cmd_install(
                self.beacon.argparse.Namespace(dir=dir, skip_layout=skip_layout))
        return buf.getvalue()

    _ITERM_STEPS = ("_install_shell_source", "install_dynamic_profile", "_sync_claude_status")
    _ALWAYS_STEPS = ("_install_cli_wrapper", "_restart_installed_service",
                     "_install_completions", "_retire_statusline")

    def test_dashboard_only_skips_iterm_steps(self):
        with mock.patch.object(self.beacon, "_is_iterm_installed", return_value=False):
            out = self._run_install()
        for name in self._ALWAYS_STEPS:
            self.assertTrue(self.mocks[name].called, f"{name} should run")
        for name in self._ITERM_STEPS:
            self.assertFalse(self.mocks[name].called, f"{name} should be skipped")
        self.assertFalse(self.mocks["_service_install"].called,
                         "the serve service is opt-in; install must not start it")
        self.assertIn("[1/3]", out)
        self.assertIn("[3/3]", out)  # includes the status-line wiring step
        self.assertIn("beacon wip", out)
        self.assertIn("beacon serve install", out)

    def test_full_runs_every_step(self):
        with mock.patch.object(self.beacon, "_is_iterm_installed", return_value=True):
            out = self._run_install()
        for name in (*self._ALWAYS_STEPS, *self._ITERM_STEPS):
            self.assertTrue(self.mocks[name].called, f"{name} should run")
        self.assertFalse(self.mocks["_service_install"].called,
                         "the serve service is opt-in; install must not start it")
        self.assertIn("[6/6]", out)

    def test_install_surfaces_profiles_iterm_will_not_load(self):
        # install is the post-upgrade step, and the upgrade is where iTerm2
        # stops loading them — writing the files and saying nothing about the
        # reload leaves the whole adapter frozen with no sign of it.
        self.mocks["_shadowed_profiles"].return_value = ["beacon-dev"]
        with mock.patch.object(self.beacon, "_is_iterm_installed", return_value=True):
            out = self._run_install()
        self.assertIn("beacon-dev", out)
        self.assertIn("--remigrate", out)

    def test_dir_reaches_the_wrapper_step(self):
        # CMD-13: `--dir` moved onto install when install-cli retired, so it is
        # the only remaining way to place the wrapper outside ~/.local/bin.
        with mock.patch.object(self.beacon, "_is_iterm_installed", return_value=False):
            self._run_install(dir="~/elsewhere/bin")
        self.assertEqual(self.mocks["_install_cli_wrapper"].call_args,
                         mock.call(Path("~/elsewhere/bin").expanduser()))

    def test_no_dir_leaves_the_wrapper_default(self):
        with mock.patch.object(self.beacon, "_is_iterm_installed", return_value=False):
            self._run_install()
        self.assertEqual(self.mocks["_install_cli_wrapper"].call_args, mock.call(None))

    def test_skip_layout_lands_every_beacon_step_and_leaves_the_prefs(self):
        # CMD-08a: `just trial-on` / `just trial-off` flip the pinned surfaces
        # often, and the layout step is the one that can quit iTerm2 — while
        # saying nothing about which copy those surfaces reach.
        real_run = self.beacon.subprocess.run
        layout_calls = []

        def fake_run(cmd, *a, **k):
            if "configure" in cmd:
                layout_calls.append(cmd[cmd.index("configure"):])
                return subprocess.CompletedProcess(cmd, 1, stdout="", stderr="")
            return real_run(cmd, *a, **k)

        with mock.patch.object(self.beacon, "_is_iterm_installed", return_value=True), \
                mock.patch.object(self.beacon.subprocess, "run", side_effect=fake_run):
            out = self._run_install(skip_layout=True)

        for name in (*self._ALWAYS_STEPS, *self._ITERM_STEPS):
            self.assertTrue(self.mocks[name].called, f"{name} should still run")
        self.assertEqual(layout_calls, [], "the layout prefs must be left alone")
        self.assertIn("[5/5]", out)
        self.assertNotIn("[6/", out)
        self.assertIn(self.beacon.LAYOUT_COMMAND, out,
                      "the skipped step should still name the command that runs it")

    def _run_install_with_layout(self, audit_rc: int, write_rc: int = 0, tty: bool = True):
        """Install with the layout audit and write stubbed, returning the output
        and the CLI argv install used. The real audit shells out to `defaults
        read`, so without this the closing line — and these tests — turn on
        whatever iTerm2 prefs the machine running the suite happens to have."""
        real_run = self.beacon.subprocess.run
        layout_calls = []

        def fake_run(cmd, *a, **k):
            if "configure" in cmd:
                layout_calls.append(cmd[cmd.index("configure"):])
                rc = write_rc if "--write" in cmd else audit_rc
                return subprocess.CompletedProcess(cmd, rc, stdout="", stderr="")
            return real_run(cmd, *a, **k)
        with mock.patch.object(self.beacon, "_is_iterm_installed", return_value=True), \
                mock.patch.object(self.beacon, "_has_tty", return_value=tty), \
                mock.patch.object(self.beacon.subprocess, "run", side_effect=fake_run):
            return self._run_install(), layout_calls

    def test_with_no_terminal_the_cosmetic_settings_are_queued(self):
        # CLI-22: the freshness nudge runs install from a slash command, where
        # nothing can confirm a restart, so the layout is queued for the next
        # time iTerm2 quits rather than skipped.
        out, calls = self._run_install_with_layout(audit_rc=1, tty=False)
        self.assertIn(["configure", "--defer", "--tab-style", "minimal", "--tab-font-size", "16", "--tab-vertical-padding", "0", "--pane-title-bar", "off", "--rich-tabs", "off"], calls)
        self.assertFalse(any("--write" in c for c in calls),
                         "a write needs a terminal to confirm the restart on")

    def test_install_completes_in_place(self):
        out, calls = self._run_install_with_layout(audit_rc=0)
        self.assertIn("no iTerm2 restart required", out)
        self.assertNotIn("DEFERRED", out)
        self.assertEqual(calls, [["configure", "--tab-style", "minimal", "--tab-font-size", "16", "--tab-vertical-padding", "0", "--pane-title-bar", "off", "--rich-tabs", "off"]],
                         "An aligned layout must not be written again")

    def test_a_drifted_layout_is_applied_not_just_reported(self):
        # CMD-08: these are app-wide prefs no dynamic profile can carry, so left
        # as advice they stayed drifted — the closing line read as "nothing left
        # to do" beneath a report saying otherwise.
        out, calls = self._run_install_with_layout(audit_rc=1, write_rc=0)
        self.assertEqual(calls, [["configure", "--tab-style", "minimal", "--tab-font-size", "16", "--tab-vertical-padding", "0", "--pane-title-bar", "off", "--rich-tabs", "off"],
                                 ["configure", "--write", "--tab-style", "minimal", "--tab-font-size", "16", "--tab-vertical-padding", "0", "--pane-title-bar", "off", "--rich-tabs", "off"]],
                         "Drift must be offered for writing, after the audit table")
        self.assertIn("no iTerm2 restart required", out)

    def test_a_declined_write_does_not_fail_the_install(self):
        # No tty to confirm on, or the user said no. The beacon-owned steps have
        # already landed, so declining is a complete answer — install reports the
        # layout as outstanding and names the command, rather than erroring.
        out, calls = self._run_install_with_layout(audit_rc=1, write_rc=1)
        self.assertIn(["configure", "--write", "--tab-style", "minimal", "--tab-font-size", "16", "--tab-vertical-padding", "0", "--pane-title-bar", "off", "--rich-tabs", "off"], calls)
        self.assertNotIn("no iTerm2 restart required", out)
        self.assertIn("need an iTerm2 restart", out)
        self.assertIn("beacon layout --write", out)


class LayoutRestartOffer(BeaconTest):
    """CMD-32 / #69: a `config` change the layout carries asks whether to
    restart iTerm2 now, and every other outcome queues the write (CLI-22)."""

    def _offer(self, audit_rc: int = 1, running: bool = True, answer: str | None = "y",
               installed: bool = True):
        calls = []

        def fake_run(cmd, *a, **k):
            calls.append(cmd[cmd.index("configure"):])
            return subprocess.CompletedProcess(cmd, audit_rc if len(calls) == 1 else 0,
                                               stdout="", stderr="")

        real_open = open

        def fake_open(path, *a, **k):
            if path != "/dev/tty":
                return real_open(path, *a, **k)
            if answer is None:
                raise OSError(6, "Device not configured")
            return io.StringIO(f"{answer}\n")

        buf = io.StringIO()
        with mock.patch.object(self.beacon, "_is_iterm_installed", return_value=installed), \
                mock.patch.object(self.beacon, "_is_iterm_running", return_value=running), \
                mock.patch.object(self.beacon.subprocess, "run", side_effect=fake_run), \
                mock.patch("builtins.open", side_effect=fake_open), \
                contextlib.redirect_stdout(buf):
            self.beacon._offer_layout_restart()
        return buf.getvalue(), [c[1:] for c in calls]

    LAYOUT = ["--tab-style", "minimal", "--tab-font-size", "16",
              "--tab-vertical-padding", "0", "--pane-title-bar", "off", "--rich-tabs", "off"]

    def test_yes_restarts_iterm2_with_the_layout(self):
        out, calls = self._offer(answer="y")
        self.assertIn("NOTE: this requires restarting iTerm2, do that now? [y/N]", out)
        self.assertEqual(calls, [self.LAYOUT, ["--write", "--yes", *self.LAYOUT]])

    def test_no_or_enter_queues_the_write_for_the_next_quit(self):
        for answer in ("n", ""):
            with self.subTest(answer=answer):
                out, calls = self._offer(answer=answer)
                self.assertIn("NOTE:", out)
                self.assertEqual(calls, [self.LAYOUT, ["--defer", *self.LAYOUT]])

    def test_no_terminal_queues_the_write_without_asking(self):
        out, calls = self._offer(answer=None)
        self.assertEqual(calls, [self.LAYOUT, ["--defer", *self.LAYOUT]])

    def test_a_closed_iterm2_is_written_without_asking(self):
        # `--defer` writes at once when iTerm2 is down and relaunches nothing,
        # so there is no restart to ask about.
        out, calls = self._offer(running=False)
        self.assertNotIn("NOTE:", out)
        self.assertEqual(calls, [self.LAYOUT, ["--defer", *self.LAYOUT]])

    def test_an_aligned_layout_asks_nothing(self):
        out, calls = self._offer(audit_rc=0)
        self.assertEqual(out, "")
        self.assertEqual(calls, [self.LAYOUT])

    def test_without_iterm2_nothing_runs(self):
        out, calls = self._offer(installed=False)
        self.assertEqual((out, calls), ("", []))


class StatuslineRetirement(unittest.TestCase):
    """STATUS-06: install takes beacon's own `statusLine` out of Claude
    Code's user settings, where a 2.x install wrote it, since the status panel
    draws those lines above the prompt and the row would repeat them. A
    `statusLine` that runs anything else is the user's, and stays."""

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.tmp = Path(self._tmp.name)
        self.beacon = _load_beacon(self.tmp)
        self.addCleanup(self._tmp.cleanup)
        self.settings = self.tmp / "settings.json"

    def _install(self):
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            self.beacon._retire_statusline(self.settings)
        return buf.getvalue()

    def test_beacons_own_statusline_is_removed(self):
        self.settings.write_text(json.dumps({
            "model": "opus", "statusLine": {"type": "command", "command": "beacon statusline"}}))
        out = self._install()
        self.assertEqual(json.loads(self.settings.read_text()), {"model": "opus"})
        self.assertIn("removed beacon's statusLine", out)

    def test_someone_elses_statusline_is_left_alone(self):
        mine = {"statusLine": {"type": "command", "command": "my-own-prompt"}}
        self.settings.write_text(json.dumps(mine))
        self.assertEqual(self._install(), "")
        self.assertEqual(json.loads(self.settings.read_text()), mine)

    def test_no_settings_file_is_left_absent(self):
        self._install()
        self.assertFalse(self.settings.exists())

    def test_unparseable_settings_are_not_clobbered(self):
        self.settings.write_text("{ not json")
        self._install()
        self.assertEqual(self.settings.read_text(), "{ not json")


class ClaudeStatusFollowsTabLook(unittest.TestCase):
    """RENDER-06b: Claude Code's OSC 7501 status reports follow `tab.look`. The
    env var in the settings `env` block is set for legacy and unset for modern.
    Install leaves a value it would have to change alone; `config tab.look` is
    the user choosing, so it writes."""

    VAR = "CLAUDE_CODE_DISABLE_TERMINAL_TITLE"

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.tmp = Path(self._tmp.name)
        self.beacon = _load_beacon(self.tmp)
        self.addCleanup(self._tmp.cleanup)
        self.settings = self.tmp / "settings.json"

    def _sync(self, look, explicit=False):
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            self.beacon._sync_claude_status(look, self.settings, explicit=explicit)
        return buf.getvalue()

    def _written(self):
        return json.loads(self.settings.read_text())

    def test_legacy_adds_to_an_existing_env_block(self):
        self.settings.write_text(json.dumps({"model": "opus", "env": {"FOO": "bar"}}))
        self._sync("legacy")
        self.assertEqual(self._written(), {"model": "opus", "env": {"FOO": "bar", self.VAR: "1"}})

    def test_legacy_creates_the_env_block_and_file_when_missing(self):
        self._sync("legacy")
        self.assertEqual(self._written(), {"env": {self.VAR: "1"}})

    def test_modern_writes_nothing_when_unset(self):
        out = self._sync("modern")
        self.assertFalse(self.settings.exists())
        self.assertIn("reports on", out)

    def test_install_leaves_a_value_it_would_change(self):
        self.settings.write_text(json.dumps({"env": {self.VAR: "1"}}))
        out = self._sync("modern")
        self.assertEqual(self._written(), {"env": {self.VAR: "1"}})
        self.assertIn("beacon config tab.look modern", out)
        self.settings.write_text(json.dumps({"env": {self.VAR: "0"}}))
        self._sync("legacy")
        self.assertEqual(self._written(), {"env": {self.VAR: "0"}})

    def test_choosing_modern_removes_the_var_and_an_emptied_env(self):
        self.settings.write_text(json.dumps({"model": "opus", "env": {self.VAR: "1"}}))
        self._sync("modern", explicit=True)
        self.assertEqual(self._written(), {"model": "opus"})

    def test_choosing_modern_keeps_the_rest_of_env(self):
        self.settings.write_text(json.dumps({"env": {"FOO": "bar", self.VAR: "1"}}))
        self._sync("modern", explicit=True)
        self.assertEqual(self._written(), {"env": {"FOO": "bar"}})

    def test_choosing_legacy_overwrites_another_value(self):
        self.settings.write_text(json.dumps({"env": {self.VAR: "0"}}))
        self._sync("legacy", explicit=True)
        self.assertEqual(self._written(), {"env": {self.VAR: "1"}})

    def test_rerun_is_a_no_op(self):
        self._sync("legacy")
        before = self.settings.read_text()
        out = self._sync("legacy")
        self.assertEqual(self.settings.read_text(), before)
        self.assertIn("reports off", out)

    def test_a_non_object_env_is_not_clobbered(self):
        self.settings.write_text(json.dumps({"env": ["nope"]}))
        out = self._sync("legacy", explicit=True)
        self.assertEqual(self._written(), {"env": ["nope"]})
        self.assertIn(f'env.{self.VAR}: "1"', out)

    def test_unparseable_settings_are_not_clobbered(self):
        self.settings.write_text("{ not json")
        out = self._sync("modern", explicit=True)
        self.assertEqual(self.settings.read_text(), "{ not json")
        self.assertIn(f"remove `env.{self.VAR}`", out)


@unittest.skipIf(sys.platform == "win32", "launchd/systemd service is POSIX-only")
class ServiceUnit(unittest.TestCase):
    """WIP-07: `serve install` writes a supervised unit that runs `serve` via
    the stable wrapper, restart-on-failure; `serve uninstall` removes it."""

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.tmp = Path(self._tmp.name)
        self.beacon = _load_beacon(self.tmp)
        self.addCleanup(self._tmp.cleanup)

    def _wrapper_file(self) -> Path:
        w = self.tmp / "beacon"
        w.write_text("#!/bin/sh\n")
        return w

    @staticmethod
    def _ok():
        return subprocess.CompletedProcess([], 0, "", "")

    @staticmethod
    def _fail(stderr="boom"):
        return subprocess.CompletedProcess([], 1, "", stderr)

    def test_wrapper_path_is_stable_local_bin(self):
        # The unit must point at the upgrade-stable wrapper, not a version-pinned
        # script path, so a plugin upgrade keeps the service working.
        self.assertTrue(str(self.beacon._wrapper_path()).endswith("/.local/bin/beacon"))

    def test_render_launchd_embeds_wrapper_keepalive_and_port(self):
        out = self.beacon._render_launchd_plist(Path("/x/beacon"), 1234, Path("/o"), Path("/e"))
        self.assertIn("<key>KeepAlive</key>", out)
        self.assertIn("<string>/x/beacon</string>", out)
        self.assertIn("<string>serve</string>", out)
        self.assertIn("<string>1234</string>", out)
        self.assertIn(f"<key>BEACON_DATA_DIR</key>\n        <string>{self.beacon.DATA_DIR}</string>", out)

    def test_render_systemd_embeds_wrapper_restart_and_port(self):
        out = self.beacon._render_systemd_unit(Path("/x/beacon"), 1234)
        self.assertIn("Restart=always", out)
        self.assertIn("ExecStart=/x/beacon serve --port 1234", out)
        self.assertIn(f"Environment=BEACON_DATA_DIR={self.beacon.DATA_DIR}", out)
        self.assertIn("WantedBy=default.target", out)

    def test_install_launchd_writes_and_loads_idempotently(self):
        wrapper = self._wrapper_file()
        plist = self.tmp / "agent.plist"
        with mock.patch.object(self.beacon, "_wrapper_path", return_value=wrapper), \
             mock.patch.object(self.beacon, "_launchd_plist_path", return_value=plist), \
             mock.patch.object(self.beacon, "_launchctl", return_value=self._ok()), \
             mock.patch.object(self.beacon, "_serve_answering", return_value=True), \
             mock.patch("sys.platform", "darwin"):
            with contextlib.redirect_stdout(io.StringIO()):
                self.assertTrue(self.beacon._service_install(8800))
                self.assertTrue(self.beacon._service_install(8800))  # idempotent
        content = plist.read_text()
        self.assertIn(str(wrapper), content)
        self.assertIn("8800", content)

    def _install_launchd(self, launchctl, answering):
        wrapper = self._wrapper_file()
        plist = self.tmp / "agent.plist"
        with mock.patch.object(self.beacon, "_wrapper_path", return_value=wrapper), \
             mock.patch.object(self.beacon, "_launchd_plist_path", return_value=plist), \
             mock.patch.object(self.beacon, "_launchctl", side_effect=launchctl), \
             mock.patch.object(self.beacon, "_serve_answering", return_value=answering), \
             mock.patch.object(self.beacon, "SERVE_START_SECONDS", 0), \
             mock.patch("sys.platform", "darwin"):
            buf = io.StringIO()
            with contextlib.redirect_stdout(buf):
                ok = self.beacon._service_install(8800)
        return ok, buf.getvalue()

    def test_install_launchd_kickstarts_after_bootstrap(self):
        # #56: launchd can load a RunAtLoad agent and defer its spawn, so
        # install starts it explicitly once bootstrap has loaded it.
        calls = []
        def launchctl(*a):
            calls.append(a)
            return self._ok()
        ok, out = self._install_launchd(launchctl, answering=True)
        self.assertTrue(ok)
        verbs = [c[0] for c in calls]
        self.assertEqual(verbs, ["bootout", "bootstrap", "kickstart"])
        self.assertEqual(calls[2][1], f"gui/{os.getuid()}/com.beacon.serve")
        self.assertIn("✓ launchd agent running", out)

    def test_install_launchd_not_answering_names_error_log(self):
        ok, out = self._install_launchd(lambda *a: self._ok(), answering=False)
        self.assertFalse(ok)
        self.assertNotIn("✓", out)
        self.assertIn("! launchd agent loaded, but nothing answers on port 8800", out)
        self.assertIn("serve.err.log", out)

    def test_install_launchd_kickstart_failure_surfaces_its_error(self):
        def launchctl(*a):
            return self._fail("Could not find service") if a[0] == "kickstart" else self._ok()
        ok, out = self._install_launchd(launchctl, answering=False)
        self.assertFalse(ok)
        self.assertIn("launchctl kickstart failed: Could not find service", out)

    def _status_launchd(self, printed):
        plist = self.tmp / "agent.plist"
        plist.write_text("x")
        with mock.patch.object(self.beacon, "_launchd_plist_path", return_value=plist), \
             mock.patch.object(self.beacon, "_launchctl", return_value=printed), \
             mock.patch.object(self.beacon, "_serve_answering", return_value=False), \
             mock.patch("sys.platform", "darwin"):
            buf = io.StringIO()
            with contextlib.redirect_stdout(buf):
                self.beacon._service_status(8800)
        return buf.getvalue()

    def test_status_launchd_reports_running_pid(self):
        printed = subprocess.CompletedProcess(
            [], 0, "gui/502/com.beacon.serve = {\n\tstate = running\n\tpid = 1665\n}\n", "")
        out = self._status_launchd(printed)
        self.assertIn("state: running (pid 1665)", out)
        self.assertIn("port:  http://127.0.0.1:8800/ does not answer", out)

    def test_status_launchd_loaded_without_process_is_not_running(self):
        printed = subprocess.CompletedProcess(
            [], 0, "gui/502/com.beacon.serve = {\n\tstate = not running\n\truns = 0\n}\n", "")
        self.assertIn("state: loaded, not running", self._status_launchd(printed))

    def test_status_launchd_unloaded(self):
        self.assertIn("state: not loaded", self._status_launchd(self._fail("Could not find service")))

    def test_install_systemd_writes_and_enables(self):
        wrapper = self._wrapper_file()
        unit = self.tmp / "beacon-serve.service"
        with mock.patch.object(self.beacon, "_wrapper_path", return_value=wrapper), \
             mock.patch.object(self.beacon, "_systemd_unit_path", return_value=unit), \
             mock.patch.object(self.beacon, "_systemctl", return_value=self._ok()), \
             mock.patch("sys.platform", "linux"):
            with contextlib.redirect_stdout(io.StringIO()):
                self.assertTrue(self.beacon._service_install(8800))
        self.assertIn("Restart=always", unit.read_text())
        self.assertIn("--port 8800", unit.read_text())

    def test_install_without_wrapper_fails(self):
        with mock.patch.object(self.beacon, "_wrapper_path",
                               return_value=self.tmp / "absent"):
            buf = io.StringIO()
            with contextlib.redirect_stdout(buf):
                self.assertFalse(self.beacon._service_install(8800))
        self.assertIn("beacon install", buf.getvalue())

    def _restart(self, platform, **supervisor):
        calls = []

        def record(result):
            def run(*a):
                calls.append(a)
                return result(a)
            return run
        patches = [mock.patch.object(self.beacon, name, side_effect=record(fn))
                   for name, fn in supervisor.items()]
        with contextlib.ExitStack() as stack:
            stack.enter_context(mock.patch("sys.platform", platform))
            for p in patches:
                stack.enter_context(p)
            buf = io.StringIO()
            with contextlib.redirect_stdout(buf):
                self.beacon._restart_installed_service()
        return calls, buf.getvalue()

    def test_restart_launchd_kills_and_respawns_a_loaded_agent(self):
        # A running serve keeps the build it started with; -k is what makes
        # kickstart replace the process rather than leave a running one be.
        calls, out = self._restart("darwin", _launchctl=lambda a: self._ok())
        target = f"gui/{os.getuid()}/com.beacon.serve"
        self.assertEqual(calls, [("print", target), ("kickstart", "-k", target)])
        self.assertIn("✓ restarted the serve service", out)

    def test_restart_launchd_leaves_an_uninstalled_agent_alone(self):
        calls, out = self._restart("darwin", _launchctl=lambda a: self._fail())
        self.assertEqual([c[0] for c in calls], ["print"])
        self.assertEqual(out, "")

    def test_restart_launchd_failure_surfaces_its_error(self):
        def launchctl(a):
            return self._fail("Operation not permitted") if a[0] == "kickstart" else self._ok()
        _, out = self._restart("darwin", _launchctl=launchctl)
        self.assertIn("! could not restart the serve service: Operation not permitted", out)

    def test_restart_systemd_restarts_an_enabled_unit(self):
        calls, out = self._restart("linux", _systemctl=lambda a: self._ok())
        self.assertEqual(calls[-2:], [("is-enabled", "beacon-serve"), ("restart", "beacon-serve")])
        self.assertIn("✓ restarted the serve service", out)

    def test_restart_systemd_leaves_a_disabled_unit_alone(self):
        def systemctl(a):
            return self._ok() if a[0] == "--version" else self._fail()
        calls, out = self._restart("linux", _systemctl=systemctl)
        self.assertNotIn("restart", [c[0] for c in calls])
        self.assertEqual(out, "")

    def test_uninstall_launchd_removes_unit(self):
        plist = self.tmp / "agent.plist"
        plist.write_text("x")
        with mock.patch.object(self.beacon, "_launchd_plist_path", return_value=plist), \
             mock.patch.object(self.beacon, "_launchctl", return_value=self._ok()), \
             mock.patch("sys.platform", "darwin"):
            with contextlib.redirect_stdout(io.StringIO()):
                self.beacon._service_uninstall()
        self.assertFalse(plist.exists())

    def test_run_supervisor_turns_missing_binary_into_nonzero(self):
        # A missing launchctl/systemctl must surface as r.stderr (a `! ...`
        # line), not an uncaught FileNotFoundError traceback.
        with mock.patch.object(self.beacon.subprocess, "run",
                               side_effect=FileNotFoundError("no launchctl")):
            r = self.beacon._launchctl("list")
        self.assertEqual(r.returncode, 1)
        self.assertIn("no launchctl", r.stderr)

    def test_supervisor_is_none_when_systemctl_absent(self):
        with mock.patch("sys.platform", "linux"), \
             mock.patch.object(self.beacon, "_systemctl", return_value=self._fail()):
            self.assertEqual(self.beacon._service_supervisor(), "none")

    def test_supervisor_is_systemd_when_systemctl_present(self):
        with mock.patch("sys.platform", "linux"), \
             mock.patch.object(self.beacon, "_systemctl", return_value=self._ok()):
            self.assertEqual(self.beacon._service_supervisor(), "systemd")

    def test_install_launchd_failure_surfaces_bootstrap_error(self):
        wrapper = self._wrapper_file()
        plist = self.tmp / "agent.plist"
        # bootout, bootstrap, and the legacy load retry all fail; the bootstrap
        # diagnostic must be the one surfaced, not the (empty) load retry.
        calls = {"bootstrap": self._fail("Bootstrap failed: 5"), "load": self._fail("")}
        def launchctl(*a):
            return calls.get(a[0], self._fail(""))
        with mock.patch.object(self.beacon, "_wrapper_path", return_value=wrapper), \
             mock.patch.object(self.beacon, "_launchd_plist_path", return_value=plist), \
             mock.patch.object(self.beacon, "_launchctl", side_effect=launchctl), \
             mock.patch("sys.platform", "darwin"):
            buf = io.StringIO()
            with contextlib.redirect_stdout(buf):
                ok = self.beacon._service_install(8800)
        self.assertFalse(ok)
        self.assertIn("Bootstrap failed: 5", buf.getvalue())

    def test_install_systemd_failure_returns_false(self):
        wrapper = self._wrapper_file()
        unit = self.tmp / "beacon-serve.service"
        with mock.patch.object(self.beacon, "_wrapper_path", return_value=wrapper), \
             mock.patch.object(self.beacon, "_systemd_unit_path", return_value=unit), \
             mock.patch.object(self.beacon, "_service_supervisor", return_value="systemd"), \
             mock.patch.object(self.beacon, "_systemctl", return_value=self._fail("enable failed")):
            buf = io.StringIO()
            with contextlib.redirect_stdout(buf):
                ok = self.beacon._service_install(8800)
        self.assertFalse(ok)
        self.assertIn("enable failed", buf.getvalue())

    def test_uninstall_launchd_failure_returns_false(self):
        plist = self.tmp / "agent.plist"
        plist.write_text("x")
        with mock.patch.object(self.beacon, "_launchd_plist_path", return_value=plist), \
             mock.patch.object(self.beacon, "_launchctl", return_value=self._fail("wedged")), \
             mock.patch("sys.platform", "darwin"):
            buf = io.StringIO()
            with contextlib.redirect_stdout(buf):
                ok = self.beacon._service_uninstall()
        self.assertFalse(ok)
        self.assertFalse(plist.exists())  # file still removed
        self.assertIn("wedged", buf.getvalue())

    def test_uninstall_systemd_removes_unit(self):
        unit = self.tmp / "beacon-serve.service"
        unit.write_text("x")
        with mock.patch.object(self.beacon, "_systemd_unit_path", return_value=unit), \
             mock.patch.object(self.beacon, "_systemctl", return_value=self._ok()), \
             mock.patch("sys.platform", "linux"):
            buf = io.StringIO()
            with contextlib.redirect_stdout(buf):
                ok = self.beacon._service_uninstall()
        self.assertTrue(ok)
        self.assertFalse(unit.exists())

    def test_is_iterm_installed_false_off_darwin(self):
        with mock.patch("sys.platform", "linux"):
            self.assertFalse(self.beacon._is_iterm_installed())


class TaskChainCcSignals(BeaconTest):
    """PROV-02: the task chain is override → PR → branch → ai-title. A /rename
    is not its own tier — the harvest folds it into `override.task` (see
    ReadCcSignals), so it competes as an override. ai-title is the weakest
    fallback, below branch."""

    def test_override_beats_pr_and_branch(self):
        # The tier a harvested /rename lands in: an explicit task (whether from
        # `beacon set task` or a /rename) wins over the derived PR/branch tiers.
        self.beacon.write_state("override.task", "find me")
        with mock.patch.object(self.beacon, "p_pr_title", return_value="a PR"), \
             mock.patch.object(self.beacon, "p_branch", return_value="a-branch"):
            state = self.beacon.resolve(Path("/tmp"))
        self.assertEqual(state["task"], "find me")
        self.assertEqual(state["task_provider"], "override")

    def test_branch_beats_ai_title(self):
        self.beacon.write_state("cc.ai_title", "Auto summary")
        with mock.patch.object(self.beacon, "p_pr_title", return_value=None), \
             mock.patch.object(self.beacon, "p_branch", return_value="feature-x"):
            state = self.beacon.resolve(Path("/tmp"))
        self.assertEqual(state["task"], "feature-x")
        self.assertEqual(state["task_provider"], "branch")

    def test_ai_title_is_last_resort(self):
        self.beacon.write_state("cc.ai_title", "Auto summary")
        with mock.patch.object(self.beacon, "p_pr_title", return_value=None), \
             mock.patch.object(self.beacon, "p_branch", return_value=None):
            state = self.beacon.resolve(Path("/tmp"))
        self.assertEqual(state["task"], "Auto summary")
        self.assertEqual(state["task_provider"], "ai-title")

    def test_ai_title_beats_opening_command(self):
        self.beacon.write_state("cc.ai_title", "Auto summary")
        self.beacon.write_state("opening_command", "/mate:fix #53")
        with mock.patch.object(self.beacon, "p_pr_title", return_value=None), \
             mock.patch.object(self.beacon, "p_branch", return_value=None):
            state = self.beacon.resolve(Path("/tmp"))
        self.assertEqual(state["task_provider"], "ai-title")

    def test_rename_beats_opening_command(self):
        self.beacon.write_state("override.task", "renamed")
        self.beacon.write_state("opening_command", "/mate:fix #53")
        with mock.patch.object(self.beacon, "p_pr_title", return_value=None), \
             mock.patch.object(self.beacon, "p_branch", return_value=None):
            state = self.beacon.resolve(Path("/tmp"))
        self.assertEqual(state["task"], "renamed")

    def test_opening_command_fills_an_untitled_session(self):
        self.beacon.write_state("opening_command", "/mate:fix #53")
        with mock.patch.object(self.beacon, "p_pr_title", return_value=None), \
             mock.patch.object(self.beacon, "p_branch", return_value=None):
            state = self.beacon.resolve(Path("/tmp"))
        self.assertEqual(state["task"], "/mate:fix #53")
        self.assertEqual(state["task_provider"], "command")


class OpeningCommand(BeaconTest):
    """PROV-10: the command a session opened with, read off UserPromptExpansion,
    which fires only when a typed skill or custom command expands into a prompt."""

    def _expand(self, name, args="", expansion_type="slash_command"):
        payload = {"hook_event_name": "UserPromptExpansion", "expansion_type": expansion_type,
                   "command_name": name, "command_args": args,
                   "prompt": f"/{name} {args}".strip()}
        with mock.patch.object(sys, "stdin", io.StringIO(json.dumps(payload))):
            self.beacon.cmd_hook(mock.Mock(event="UserPromptExpansion"))

    def _submit(self, prompt):
        payload = {"hook_event_name": "UserPromptSubmit", "prompt": prompt}
        with mock.patch.object(sys, "stdin", io.StringIO(json.dumps(payload))):
            self.beacon.cmd_hook(mock.Mock(event="UserPromptSubmit"))

    def test_records_the_first_command_when_submit_fires_first(self):
        self._submit("/mate:fix #53")
        self._expand("mate:fix", "#53")
        self.assertEqual(self.beacon.read_state("opening_command"), "/mate:fix #53")

    def test_a_later_command_is_not_recorded_when_submit_fires_first(self):
        self._submit("fix the flaky test")
        self._submit("/anchor:commit")
        self._expand("anchor:commit")
        self.assertIsNone(self.beacon.read_state("opening_command"))

    def test_the_opener_stands_when_submit_fires_first(self):
        self._submit("/mate:fix #53")
        self._expand("mate:fix", "#53")
        self._submit("/anchor:commit")
        self._expand("anchor:commit")
        self.assertEqual(self.beacon.read_state("opening_command"), "/mate:fix #53")

    def test_the_opener_stands_when_expansion_fires_first(self):
        self._expand("mate:fix", "#53")
        self._submit("/mate:fix #53")
        self._expand("anchor:commit")
        self._submit("/anchor:commit")
        self.assertEqual(self.beacon.read_state("opening_command"), "/mate:fix #53")

    def test_a_synthetic_prompt_does_not_take_the_first_slot(self):
        self._submit("<task-notification>done</task-notification>")
        self._submit("/mate:fix #53")
        self._expand("mate:fix", "#53")
        self.assertEqual(self.beacon.read_state("opening_command"), "/mate:fix #53")

    def test_records_the_first_prompt_when_it_is_a_command(self):
        self._expand("mate:fix", "#53")
        self.assertEqual(self.beacon.read_state("opening_command"), "/mate:fix #53")

    def test_a_command_with_no_args_records_its_name(self):
        self._expand("anchor:backlog")
        self.assertEqual(self.beacon.read_state("opening_command"), "/anchor:backlog")

    def test_a_later_command_is_a_step_not_the_headline(self):
        self.beacon._write_latest_turn("human", "fix the flaky test")
        self._expand("anchor:commit")
        self.assertIsNone(self.beacon.read_state("opening_command"))

    def test_the_opener_stands_through_later_commands(self):
        self._expand("mate:fix", "#53")
        self.beacon._write_latest_turn("human", "/mate:fix #53")
        self._expand("anchor:commit")
        self.assertEqual(self.beacon.read_state("opening_command"), "/mate:fix #53")

    def test_an_mcp_prompt_is_not_recorded(self):
        self._expand("mcp__docs__summarize", "x", expansion_type="mcp_prompt")
        self.assertIsNone(self.beacon.read_state("opening_command"))

    def test_args_are_one_display_safe_line(self):
        self._expand("mate:fix", "#53\n  and the\x1b[31m flaky   test")
        self.assertEqual(self.beacon.read_state("opening_command"),
                         "/mate:fix #53 and the[31m flaky test")

    def test_fresh_start_wipes_it(self):
        self.beacon.write_state("opening_command", "/mate:fix #53")
        self.beacon._wipe_session_for_fresh_start()
        self.assertIsNone(self.beacon.read_state("opening_command"))

    def test_a_fresh_start_reopens_the_first_slot(self):
        self._submit("fix the flaky test")
        self.beacon._wipe_session_for_fresh_start()
        self._submit("/mate:fix #53")
        self._expand("mate:fix", "#53")
        self.assertEqual(self.beacon.read_state("opening_command"), "/mate:fix #53")


class ReadCcSignals(BeaconTest):
    """Harvesting /color, /rename, ai-title from the transcript tail."""

    def _write_transcript(self, records):
        p = self.data_dir / "transcript.jsonl"
        p.write_text("\n".join(json.dumps(r) for r in records) + "\n")
        self.beacon.write_state("transcript_path", str(p))
        return p

    def test_harvests_latest_of_each_type(self):
        self._write_transcript([
            {"type": "agent-color", "agentColor": "blue"},
            {"type": "custom-title", "customTitle": "old name"},
            {"type": "agent-color", "agentColor": "pink"},
            {"type": "custom-title", "customTitle": "find me"},
            {"type": "ai-title", "aiTitle": "Auto summary"},
        ])
        self.beacon._read_cc_signals()
        self.assertEqual(self.beacon.read_state("cc.agent_color"), "pink")
        self.assertEqual(self.beacon.read_state("cc.custom_title"), "find me")
        self.assertEqual(self.beacon.read_state("cc.ai_title"), "Auto summary")

    def test_absent_type_keeps_prior_value(self):
        self.beacon.write_state("cc.custom_title", "kept")
        self._write_transcript([{"type": "agent-color", "agentColor": "red"}])
        self.beacon._read_cc_signals()
        self.assertEqual(self.beacon.read_state("cc.custom_title"), "kept",
                         "A type missing from the tail must not blank its prior value")
        self.assertEqual(self.beacon.read_state("cc.agent_color"), "red")

    def test_new_custom_title_folds_into_task_override(self):
        # PROV-02: a /rename is shorthand for `beacon set task`, so a changed
        # custom-title lands in override.task and thus wins the chain.
        self._write_transcript([{"type": "custom-title", "customTitle": "renamed"}])
        self.beacon._read_cc_signals()
        self.assertEqual(self.beacon.read_state("override.task"), "renamed")

    def test_unchanged_custom_title_does_not_clobber_task(self):
        # Recency-wins: a later `beacon set task` must survive the next harvest.
        # The custom-title is unchanged from the last harvest, so the fold is a
        # no-op and the fresher agent label stands.
        self.beacon.write_state("cc.custom_title", "renamed")
        self.beacon.write_state("override.task", "agent label")
        self._write_transcript([{"type": "custom-title", "customTitle": "renamed"}])
        self.beacon._read_cc_signals()
        self.assertEqual(self.beacon.read_state("override.task"), "agent label")

    def test_absent_custom_title_leaves_task_untouched(self):
        self.beacon.write_state("override.task", "agent label")
        self._write_transcript([{"type": "agent-color", "agentColor": "red"}])
        self.beacon._read_cc_signals()
        self.assertEqual(self.beacon.read_state("override.task"), "agent label")

    def test_no_transcript_is_noop(self):
        self.beacon._read_cc_signals()
        self.assertIsNone(self.beacon.read_state("cc.custom_title"))

    def test_fresh_start_wipes_cc_signals(self):
        for f in ("cc.custom_title", "cc.agent_color", "cc.ai_title"):
            self.beacon.write_state(f, "x")
        self.beacon._wipe_session_for_fresh_start()
        for f in ("cc.custom_title", "cc.agent_color", "cc.ai_title"):
            self.assertIsNone(self.beacon.read_state(f))


class SessionsPayloadProject(BeaconTest):
    """The row reads the project the way the render chain does — override
    (OVR-01) above the anchor — so `beacon set project` repairs the tab and
    the sessions view together rather than leaving them disagreeing."""

    def _seed(self):
        sh = self.beacon.session_hash()
        self.beacon.write_state("anchor.project", "acme/widget")
        self.beacon.write_state("anchor.cwd", "/tmp/x")
        return sh

    def test_override_outranks_the_anchor(self):
        sh = self._seed()
        self.beacon.write_state("override.project", "widget-api")
        row = self.beacon._resolve_session(sh, compute_branch=False)
        self.assertEqual(row["project"], "widget-api")

    def test_the_anchor_answers_when_nothing_is_pinned(self):
        sh = self._seed()
        row = self.beacon._resolve_session(sh, compute_branch=False)
        self.assertEqual(row["project"], "acme/widget")


class SessionsPayloadColor(BeaconTest):
    """The /color signal is sessions-view metadata exposed in the wip payload."""

    def _seed_session(self):
        sh = self.beacon.session_hash()
        self.beacon.write_state("anchor.project", "acme/widget")
        self.beacon.write_state("anchor.cwd", "/tmp/x")
        return sh

    def test_agent_color_in_payload(self):
        sh = self._seed_session()
        self.beacon.write_state("cc.agent_color", "pink")
        row = self.beacon._resolve_session(sh, compute_branch=False)
        self.assertEqual(row["agent_color"], "pink")

    def test_no_color_is_none(self):
        sh = self._seed_session()
        row = self.beacon._resolve_session(sh, compute_branch=False)
        self.assertIsNone(row["agent_color"])


class PauseClearScreen(BeaconTest):
    """#8: `pause --clear-screen` sets status=paused AND drives the CLI's
    clear-screen; without the flag it must not clear."""

    def test_clear_screen_flag_invokes_cli(self):
        args = self.beacon.argparse.Namespace(note=[], clear_screen=True)
        self.beacon.cmd_pause(args)
        self.assertIn(("clear-screen",), self.cli_calls)
        self.assertEqual(self.beacon.read_mode()[0], "pause")

    def test_without_flag_does_not_clear(self):
        args = self.beacon.argparse.Namespace(note=[], clear_screen=False)
        self.beacon.cmd_pause(args)
        self.assertNotIn(("clear-screen",), self.cli_calls)
        self.assertEqual(self.beacon.read_mode()[0], "pause")


class JsonPayload(BeaconTest):
    """CMD-15: `beacon json` is the handoff contract another tool reads.

    It had no coverage before 2.5.0, which is how it came to ship three of the
    seven keys `resolve()` returns while documenting "signals, providers,
    description" — `jq -r .task` printed `null` unconditionally, and nothing
    failed."""

    def _payload(self):
        buf = io.StringIO()
        with mock.patch.object(self.beacon, "resolve_url", return_value=("", "")), \
                contextlib.redirect_stdout(buf):
            self.beacon.cmd_json(self.beacon.argparse.Namespace())
        return json.loads(buf.getvalue())

    def test_carries_every_signal_with_its_provider(self):
        self.beacon.write_state("override.task", "ship it")
        p = self._payload()
        self.assertEqual(p["task"], "ship it")
        self.assertEqual(p["task_provider"], "override")
        self.assertTrue(p["project"])
        self.assertTrue(p["project_provider"])

    def test_absent_task_is_null_with_a_null_provider(self):
        # RES-04: absent, not "". A consumer distinguishing "no task" from "a
        # task that resolved empty" needs the difference.
        with mock.patch.object(self.beacon, "p_pr_title", return_value=""), \
                mock.patch.object(self.beacon, "p_branch", return_value=""):
            p = self._payload()
        self.assertIsNone(p["task"])
        self.assertIsNone(p["task_provider"])

    def test_task_provider_distinguishes_a_branch_fallback(self):
        # The branch name is the task chain's third tier (PROV-02), so `task` and
        # `branch` are routinely byte-identical. Only the provider tells a chosen
        # label from a fallback, which is what anchor#2 needs to drop the dupe.
        with mock.patch.object(self.beacon, "p_pr_title", return_value=""), \
                mock.patch.object(self.beacon, "p_branch", return_value="my-branch"):
            p = self._payload()
        self.assertEqual(p["task"], p["branch"])
        self.assertEqual(p["task_provider"], "branch")

    def test_mode_is_the_nested_tuple(self):
        self.beacon.write_mode("release", "cutting v2.5")
        p = self._payload()
        self.assertEqual(p["mode"], {"name": "release", "note": "cutting v2.5",
                                     "glyph": self.beacon.MODE_SPECS["release"]["glyph"],
                                     "stood_down": False, "inactive": False})
        self.assertNotIn("note", p, "the note rides the mode, never a sibling key")

    def test_dev_cycle_reports_the_default_mode(self):
        p = self._payload()
        self.assertEqual(p["mode"], {"name": "dev", "note": "", "glyph": "", "stood_down": False, "inactive": False})

    def test_axes_are_separate_keys(self):
        self.beacon.write_mode("release", "")
        self.beacon.write_state("activity", "blocked")
        p = self._payload()
        self.assertEqual(p["mode"]["name"], "release")
        self.assertEqual(p["activity"], "blocked")

    def test_no_provider_key_for_either_axis(self):
        # One writer each, so naming a tier would invent a distinction (RES-06).
        p = self._payload()
        self.assertNotIn("mode_provider", p)
        self.assertNotIn("activity_provider", p)

    def test_merged_status_keys_are_gone(self):
        p = self._payload()
        for retired in ("status", "status_provider", "description"):
            self.assertNotIn(retired, p,
                             f"{retired} was removed in 2.5.0 with no alias — an "
                             "alias would re-merge the axes")

    def test_shape_matches_the_sessions_payload(self):
        """The two published payloads must describe `mode` identically.

        They diverged once: this one nested the tuple while `wip.json` emitted a
        flat `mode` string beside a top-level `note`. Same tool, same concept,
        two shapes — and a consumer reading both needed two accessors.
        """
        self.beacon.write_mode("retro", "writing it up")
        self.beacon.write_state("anchor.project", "acme/widget")
        self.beacon.write_state("anchor.cwd", str(self.data_dir))
        single = self._payload()["mode"]
        record = self.beacon._resolve_session(self.beacon.session_hash())
        self.assertIsNotNone(record, "the session must resolve into the sessions payload")
        self.assertEqual(single, record["mode"])
        self.assertEqual(sorted(single), ["glyph", "inactive", "name", "note", "stood_down"])


class StatusLineProvider(BeaconTest):
    """STATUS-01: the Claude Code status-line provider (the footer row Claude
    owns, no terminal overlap) prints the pause reason and the resolved URL as an
    OSC-8 link — empty otherwise, since project/task/status are carried by the
    tab."""

    def _run(self):
        buf = io.StringIO()
        with mock.patch.object(self.beacon.sys, "stdin", io.StringIO('{"cwd":"/x"}')), \
             contextlib.redirect_stdout(buf):
            sys.stdout.write("".join(line + "\n" for line in self.beacon._status_lines()))
        return buf.getvalue()

    def test_a_note_renders_its_markdown_emphasis(self):
        # STATUS-01a: the same note reaches line 2 of the tab (TITLE-05a),
        # so the two surfaces must not disagree about what its markers meant.
        self.beacon.write_mode("pause", "pick this up with **anchor**")
        out = self._run()
        self.assertIn("\033[1manchor\033[22m", out)
        self.assertNotIn("**", out)

    def test_paused_with_reason_prints_glyph_and_reason(self):
        self.beacon.write_mode("pause", "waiting on CI")
        out = self._run()
        self.assertIn("waiting on CI", out)
        self.assertIn(self.beacon.MODE_SPECS["pause"]["glyph"], out)  # ⏸
        self.assertIn("\033[", out)  # ANSI color

    def test_not_paused_prints_nothing(self):
        self.beacon.write_state("activity", "working")
        self.assertEqual(self._run(), "")

    def test_paused_without_reason_prints_nothing(self):
        self.beacon.write_mode("pause")
        self.assertEqual(self._run(), "")

    def test_multiline_reason_collapsed_to_one_line(self):
        self.beacon.write_mode("pause", "line one\nline two")
        out = self._run()
        self.assertIn("line one line two", out)
        self.assertEqual(out.count("\n"), 1)  # only the trailing newline

    def test_resolved_url_renders_as_osc8_link(self):
        url = "https://github.com/acme/widgets/pull/42"
        self.beacon.write_state("resolved.url", url)
        self.beacon.write_state("resolved.url_label", "acme/widgets#42")
        out = self._run()
        # The full OSC-8 wrapper, not just the label: the label alone would pass
        # even if the sequence were dropped, which is the whole feature.
        self.assertIn(f"\033]8;;{url}\a", out)
        self.assertIn("acme/widgets#42", out)
        self.assertIn("\033]8;;\a", out)
        # The bare URL never appears as text — the label is the click target.
        self.assertNotIn(f" {url} ", out)

    def test_no_resolved_url_prints_nothing(self):
        self.assertEqual(self._run(), "")

    def test_url_falls_back_to_itself_when_unlabelled(self):
        url = "https://github.com/acme/widgets"
        self.beacon.write_state("resolved.url", url)
        self.assertIn(f"\033]8;;{url}\a{url}\033]8;;\a", self._run())

    def _visible(self, row):
        """Strip OSC-8 wrappers and SGR so assertions read like the rendered row."""
        return re.sub(r"\x1b\]8;;[^\a]*\a|\x1b\[[0-9;]*m", "", row).rstrip("\n")

    def _touch(self, ref, url, project, title="", landed=()):
        # tack IS on PATH on a dev machine, so an unmocked _record_deliverable
        # shells out and reads the author's real routes — slow and dependent on
        # state no test controls. `landed` stands in for the URLs whose tack has
        # gone done.
        with mock.patch.object(self.beacon, "_tack_landed_urls",
                               return_value=set(landed)):
            self.beacon._record_deliverable(ref, url, project)
        if title:
            self.beacon._update_links(url, title=title)


    def _lines(self):
        return self._visible(self._run()).split("\n")

    def test_open_work_splits_by_kind_crs_above_issues(self):
        self._touch("!3", "https://x.test/w/-/merge_requests/3", "gh:acme/widgets")
        self._touch("#4", "https://x.test/w/issues/4", "gh:acme/widgets")
        self._touch("#75", "https://x.test/o/issues/75", "gh:other/otherproj")
        # CRs lead; issues follow, newest first, each led by its project.
        self.assertEqual(self._lines(), ["widgets!3", "otherproj#75 · widgets#4"])

    def test_an_epic_and_a_milestone_share_the_issue_line(self):
        # They are what the work is *for*, like an issue — so they trail the CRs
        # rather than each claiming a line and wrapping the row.
        self._touch("!3", "https://gl.test/acme/widgets/-/merge_requests/3", "gl:acme/widgets")
        self._touch("&7", "https://gl.test/groups/acme/-/epics/7", "gl:acme")
        self._touch("%2", "https://gl.test/acme/widgets/-/milestones/2", "gl:acme/widgets")
        # An epic belongs to a group, so the group is what qualifies it.
        self.assertEqual(self._lines(), ["widgets!3", "widgets%2 · acme&7"])

    def test_each_deliverable_is_its_own_link(self):
        self._touch("#4", "https://x.test/w/issues/4", "gh:acme/widgets")
        self._touch("#75", "https://x.test/o/issues/75", "gh:other/otherproj")
        out = self._run()
        self.assertIn("\033]8;;https://x.test/w/issues/4\awidgets#4", out)
        self.assertIn("\033]8;;https://x.test/o/issues/75\aotherproj#75", out)

    def test_crs_carry_more_weight_than_issues(self):
        self._touch("#9", "https://x.test/w/pull/9", "gh:acme/widgets")
        self._touch("#4", "https://x.test/w/issues/4", "gh:acme/widgets")
        out = self._run()
        # Same hue, two weights — a CR reads as the actionable thing, the issue
        # as its context. On GitHub both render `#<n>`, so weight is the cue.
        self.assertIn(f"\033[{self.beacon.STATUSLINE_CR_SGR}m"
                      "\033]8;;https://x.test/w/pull/9\a#9", out)
        self.assertIn(f"\033[{self.beacon.STATUSLINE_ISSUE_SGR}m"
                      "\033]8;;https://x.test/w/issues/4\a#4", out)

    def test_retouch_moves_to_the_front_without_duplicating(self):
        self._touch("#4", "https://x.test/w/issues/4", "gh:acme/widgets")
        self._touch("#9", "https://x.test/w/issues/9", "gh:acme/widgets")
        self._touch("#4", "https://x.test/w/issues/4", "gh:acme/widgets")
        self.assertEqual(self._lines(), ["#4 · #9"])

    def test_items_on_a_line_share_one_separator(self):
        for n in (4, 5, 6):
            self._touch(f"#{n}", f"https://x.test/w/issues/{n}", "gh:acme/widgets")
        line = self._lines()[0]
        self.assertEqual(line, "#6 · #5 · #4")
        self.assertNotIn(",", line)

    def test_delivered_work_leads_on_its_own_line(self):
        url = "https://x.test/w/pull/9"
        self._touch("#4", "https://x.test/w/issues/4", "gh:acme/widgets")
        self._touch("#9", url, "gh:acme/widgets", landed=[url])
        self.assertEqual(self._lines(), ["#9 merged 🏁", "#4"])

    def test_delivered_ref_is_struck_but_the_verb_carries_it(self):
        url = "https://x.test/w/pull/9"
        self._touch("#9", url, "gh:acme/widgets", landed=[url])
        out = self._run()
        # Strike wraps the ref text only — a four-character strike is too subtle
        # to be the signal, so the word and glyph outside it do the work.
        self.assertIn("\a\033[9m#9\033[29m\033]8;;\a", out)
        self.assertIn("merged 🏁", out)

    def test_a_release_is_delivered_without_asking_tack(self):
        # A /releases/tag/ URL only exists once published, so the kind settles
        # it — no tack route required.
        self._touch("v2.0.0", "https://x.test/w/releases/tag/v2.0.0", "gh:acme/widgets")
        self.assertEqual(self._lines(), ["v2.0.0 released 🚀"])

    def test_a_cr_carries_a_title(self):
        self._touch("#9", "https://x.test/w/pull/9", "gh:acme/widgets",
                    title="Rework the cart drawer")
        self.assertEqual(self._lines(), ["#9 Rework the cart drawer"])

    def test_issues_stay_bare(self):
        # Several issues share a line; titling each would wrap the row the cap
        # exists to prevent.
        self._touch("#4", "https://x.test/w/issues/4", "gh:acme/widgets",
                    title="Some issue summary")
        self.assertEqual(self._lines(), ["#4"])

    def test_an_issue_filed_this_session_carries_its_title_on_its_own_line(self):
        # Filing it is the session's own act, so it earns the width; the issues
        # it only picked up keep sharing the bare line under it.
        self._touch("#9", "https://x.test/w/pull/9", "gh:acme/widgets", title="Rework the cart")
        self._touch("#4", "https://x.test/w/issues/4", "gh:acme/widgets", title="Old context")
        self._touch("#5", "https://x.test/w/issues/5", "gh:acme/widgets", title="More context")
        self._touch("#12", "https://x.test/w/issues/12", "gh:acme/widgets", title="Cart drops items")
        self.beacon.write_state("announced.filed", json.dumps(["https://x.test/w/issues/12"]))
        self.assertEqual(self._lines(), ["#9 Rework the cart", "#12 Cart drops items", "#5 · #4"])

    def test_a_long_title_is_ellipsized(self):
        self._touch("#9", "https://x.test/w/pull/9", "gh:acme/widgets", title="x" * 200)
        title = self._lines()[0].split(" ", 1)[1]
        self.assertEqual(len(title), self.beacon.STATUSLINE_TITLE_MAX)
        self.assertTrue(title.endswith("…"))

    def test_a_title_survives_a_later_touch_that_has_none(self):
        # The title lives on the forge record, not the entry, so re-recording
        # entries can't blank it.
        url = "https://x.test/w/pull/9"
        self._touch("#9", url, "gh:acme/widgets", title="Rework the cart drawer")
        self._touch("#4", "https://x.test/w/issues/4", "gh:acme/widgets")
        self.assertEqual(self._lines()[0], "#9 Rework the cart drawer")

    def test_a_delivered_cr_drops_its_title(self):
        # The delivered line is a ledger, not a worklist — the verb is the point.
        url = "https://x.test/w/pull/9"
        self._touch("#9", url, "gh:acme/widgets",
                    title="Rework the cart drawer", landed=[url])
        self.assertEqual(self._lines(), ["#9 merged 🏁"])

    def test_oldest_drops_past_the_cap(self):
        for n in range(self.beacon.DELIVERABLES_MAX + 3):
            self._touch(f"#{n}", f"https://x.test/w/issues/{n}", "gh:acme/widgets")
        entries = self.beacon.read_state_json("deliverables", [])
        self.assertEqual(len(entries), self.beacon.DELIVERABLES_MAX)
        self.assertEqual(entries[0]["ref"], "#3")   # #0..#2 aged out
        self.assertEqual(entries[-1]["ref"], f"#{self.beacon.DELIVERABLES_MAX + 2}")

    def test_deliverables_supersede_the_single_url(self):
        # A branch-tree URL resolves while the session has already touched a
        # deliverable — the accumulated work is the more useful answer.
        self.beacon.write_state("resolved.url", "https://x.test/w/tree/main")
        self.beacon.write_state("resolved.url_label", "acme/widgets")
        self._touch("#4", "https://x.test/w/issues/4", "gh:acme/widgets")
        self.assertEqual(self._visible(self._run()), "#4")

    def test_pause_reason_and_link_share_one_row(self):
        self.beacon.write_mode("pause", "waiting on CI")
        self.beacon.write_state("resolved.url", "https://example.test/1")
        self.beacon.write_state("resolved.url_label", "ex#1")
        out = self._run()
        self.assertIn("waiting on CI", out)
        self.assertIn("ex#1", out)
        self.assertIn(self.beacon.STATUSLINE_SEPARATOR, out)
        self.assertEqual(out.count("\n"), 1)
        # Reason leads: it answers "why is this parked" before "where is it".
        self.assertLess(out.index("waiting on CI"), out.index("ex#1"))


GL = "https://gl.test"


def _mr(project, n):
    return f"{GL}/acme/{project}/-/merge_requests/{n}"


def _gl_issue(project, n):
    return f"{GL}/acme/{project}/-/issues/{n}"


class StatusLineLinks(BeaconTest):
    """STATUS-03 (#66): each CR is titled from its own forge record, CRs
    that wait on each other render as a tree, a CR names the issues it closes,
    and an issue brings what it links to onto the row."""

    def setUp(self):
        super().setUp()
        landed = mock.patch.object(self.beacon, "_tack_landed_urls", return_value=set())
        landed.start()
        self.addCleanup(landed.stop)

    def _touch(self, url, **record):
        self.beacon._record_deliverable(self.beacon._deliverable_suffix(url), url,
                                        self.beacon._project_id_from_url(url))
        if record:
            self.beacon._update_links(url, **record)

    def _raw(self, columns=None):
        buf = io.StringIO()
        env = {"COLUMNS": str(columns)} if columns else {}
        with mock.patch.dict(os.environ, env), \
             mock.patch.object(self.beacon.sys, "stdin", io.StringIO("{}")), \
             contextlib.redirect_stdout(buf):
            sys.stdout.write("".join(line + "\n" for line in self.beacon._status_lines()))
        return buf.getvalue()

    def _lines(self, columns=None):
        plain = re.sub(r"\x1b\]8;;[^\a]*\a|\x1b\[[0-9;]*m", "", self._raw(columns))
        return plain.rstrip("\n").split("\n")

    def test_each_cr_carries_its_own_title(self):
        self._touch(_mr("site", 5), title="Add a settings page")
        self._touch(_mr("theme", 3), title="Share the chrome")
        self.assertEqual(self._lines(),
                         ["theme!3 Share the chrome · site!5 Add a settings page"])

    def test_the_merge_order_renders_as_a_tree(self):
        # The six MRs from #66: site:!5 waits on four, skills:!14 on site:!5.
        prereqs = [_mr("toolbox", 159), _mr("agent", 47), _mr("theme", 3), _mr("site", 16)]
        for url in prereqs:
            self._touch(url)
        self._touch(_mr("site", 5), waits_on=prereqs)
        self._touch(_mr("skills", 14), waits_on=[_mr("site", 5)])
        self.assertEqual(self._lines(), [
            "site!16",
            "theme!3",
            "agent!47",
            "toolbox!159",
            "  ↳ site!5",
            "    ↳ skills!14",
        ])

    def test_crs_outside_the_graph_keep_one_line_above_it(self):
        self._touch(_mr("lib", 54))
        self._touch(_mr("site", 2), waits_on=[_mr("lib", 54)])
        self._touch(_mr("other", 7))
        self._touch(_mr("more", 8))
        self.assertEqual(self._lines(), ["more!8 · other!7", "lib!54", "  ↳ site!2"])

    def test_a_branch_reads_under_its_own_parent(self):
        # A ← B ← C and A ← D: C belongs under B, not under the block of every
        # entry one level down.
        a, b, c, d = (_mr("x", n) for n in (1, 2, 3, 4))
        self._touch(a)
        self._touch(b, waits_on=[a])
        self._touch(c, waits_on=[b])
        self._touch(d, waits_on=[a])
        self.assertEqual(self._lines(), ["!1", "  ↳ !4", "  ↳ !2", "    ↳ !3"])

    def test_a_dependency_off_the_row_draws_no_tree(self):
        self._touch(_mr("site", 5), waits_on=[_mr("gone", 1)])
        self.assertEqual(self._lines(), ["!5"])

    def test_a_cycle_still_renders_every_cr(self):
        a, b = _mr("x", 1), _mr("x", 2)
        self._touch(a, waits_on=[b])
        self._touch(b, waits_on=[a])
        lines = self._lines()
        self.assertEqual(len(lines), 2)
        self.assertEqual({line.strip().removeprefix("↳ ") for line in lines}, {"!1", "!2"})

    def test_a_cycle_keeps_the_edges_of_what_waits_on_it(self):
        a, b, c = _mr("x", 1), _mr("x", 2), _mr("x", 3)
        loose, trees = self.beacon._dependency_layout([c, a, b], {a: [b], b: [a], c: [a]})
        self.assertEqual(loose, [])
        self.assertEqual(trees, [[(0, b), (1, a), (2, c)]])

    def test_a_cr_names_the_issues_it_closes_and_they_leave_the_issue_line(self):
        self._touch(_gl_issue("site", 12))
        self._touch(_gl_issue("site", 13))
        self._touch(_mr("site", 5), title="Add a settings page",
                    closes=[_gl_issue("site", 12), _gl_issue("lib", 9)])
        self.assertEqual(self._lines(),
                         ["site!5 Add a settings page (closes site#12, lib#9)", "site#13"])

    def test_closes_matches_either_gitlab_issue_spelling(self):
        self._touch(f"{GL}/acme/site/-/work_items/12")
        self._touch(_mr("site", 5), closes=[_gl_issue("site", 12)])
        self.assertEqual(self._lines(), ["!5 (closes #12)"])

    def test_issues_that_block_each_other_form_a_tree(self):
        self._touch(_gl_issue("site", 1))
        self._touch(_gl_issue("site", 2), waits_on=[_gl_issue("site", 1)])
        self.assertEqual(self._lines(), ["#1", "  ↳ #2"])

    def test_an_over_wide_line_shortens_titles_before_dropping_them(self):
        self._touch(_mr("site", 5), title="A" * 60)
        self._touch(_mr("site", 6), title="B" * 20)
        wide = self._lines()[0]
        self.assertGreater(len(wide), 70)
        fitted = self._lines(columns=70)[0]
        self.assertLessEqual(len(fitted), 70)
        # The short title survives whole: capping trims the longest first.
        self.assertIn("B" * 20, fitted)
        self.assertIn("!5 AAAA", fitted)

    def test_a_line_too_narrow_for_titles_keeps_every_ref(self):
        self._touch(_mr("site", 5), title="A" * 60, closes=[_gl_issue("site", 12)])
        self._touch(_mr("site", 6), title="B" * 60)
        self.assertEqual(self._lines(columns=30), ["!6 · !5 (closes #12)"])

    def test_a_cr_the_forge_merged_this_session_moves_to_the_delivered_line(self):
        self.beacon.write_state("session_started_at", "2026-10-13T09:00:00+00:00")
        self._touch(_mr("site", 4))
        self._touch(_mr("site", 5), title="Add a settings page", state="merged",
                    landed_at="2026-10-13T10:00:00Z", waits_on=[_mr("site", 4)])
        self.assertEqual(self._lines(), ["!5 merged 🏁", "!4"])

    def test_a_cr_closed_unmerged_reads_closed_not_merged(self):
        self.beacon.write_state("session_started_at", "2026-10-13T09:00:00+00:00")
        self._touch(_mr("site", 5), state="closed", landed_at="2026-10-13T10:00:00Z")
        self.assertEqual(self._lines(), ["!5 closed ✗"])

    def test_an_issue_the_forge_closed_this_session_is_delivered(self):
        self.beacon.write_state("session_started_at", "2026-10-13T09:00:00+00:00")
        self._touch(_gl_issue("site", 12), state="closed", landed_at="2026-10-13T10:00:00Z")
        self.assertEqual(self._lines(), ["#12 closed ✓"])

    def test_work_the_forge_landed_before_the_session_leaves_the_row(self):
        self.beacon.write_state("session_started_at", "2026-10-13T09:00:00+00:00")
        self._touch(_mr("site", 5), state="merged", landed_at="2026-10-12T10:00:00Z")
        self._touch(_mr("site", 6), state="open")
        self.assertEqual(self._lines(), ["!6"])

    def test_without_a_session_stamp_forge_landed_work_leaves_the_row(self):
        self._touch(_mr("site", 5), state="merged", landed_at="2026-10-13T10:00:00Z")
        self._touch(_mr("site", 6))
        self.assertEqual(self._lines(), ["!6"])

    def test_forge_landed_work_is_not_read_again(self):
        self.beacon.write_state("session_started_at", "2026-10-13T09:00:00+00:00")
        self._touch(_mr("site", 5), state="merged", landed_at="2026-10-13T10:00:00Z",
                    fetched_at="2020-01-01T00:00:00+00:00")
        self.assertEqual(self.beacon._stale_link_urls(), [])

    def test_what_the_forge_closed_is_read_again_so_a_reopen_returns(self):
        self.beacon.write_state("session_started_at", "2026-10-13T09:00:00+00:00")
        issue = _gl_issue("site", 12)
        self._touch(issue, state="closed", landed_at="2026-10-13T10:00:00Z",
                    fetched_at="2020-01-01T00:00:00+00:00")
        self.assertEqual(self.beacon._stale_link_urls(), [issue])
        self.beacon._update_links(issue, state="open", landed_at="")
        self.assertEqual(self._lines(), ["#12"])

    def test_a_row_with_every_entry_filtered_falls_back_to_the_resolved_url(self):
        self.beacon.write_state("session_started_at", "2026-10-13T09:00:00+00:00")
        self.beacon.write_state("resolved.url", "https://example.com/acme/site")
        self._touch(_mr("site", 5), state="merged", landed_at="2026-10-12T10:00:00Z")
        self.assertEqual(self._lines(), ["https://example.com/acme/site"])

    def test_a_stack_hangs_off_its_base_and_a_dependency_waits_on_it(self):
        base, mid, tip = _mr("site", 20), _mr("site", 21), _mr("site", 22)
        self._touch(_mr("toolbox", 159))
        self._touch(base)
        self._touch(mid, stacked_on=[base])
        self._touch(tip, stacked_on=[mid])
        self._touch(_mr("site", 5), waits_on=[_mr("toolbox", 159)])
        self.assertEqual(self._lines(), [
            "toolbox!159", "  ↳ site!5",
            "site!20", "  ├ !21", "  └ !22",
        ])

    def test_a_stack_declared_as_a_dependency_too_reads_as_a_stack(self):
        base, tip = _mr("site", 20), _mr("site", 21)
        self._touch(base)
        self._touch(tip, stacked_on=[base], waits_on=[base])
        self.assertEqual(self._lines(), ["!20", "  └ !21"])

    def test_a_stacked_cr_that_also_waits_elsewhere_stays_under_its_base(self):
        base, tip, other = _mr("site", 20), _mr("site", 21), _mr("toolbox", 159)
        self._touch(other)
        self._touch(base)
        self._touch(tip, stacked_on=[base], waits_on=[other])
        self.assertEqual(self._lines(), ["toolbox!159", "site!20", "  └ !21"])

    def test_two_stacks_off_one_base_fork_and_a_rail_holds_the_column(self):
        base, left, left_tip, right = _mr("site", 20), _mr("site", 21), _mr("site", 23), _mr("site", 22)
        self._touch(base)
        self._touch(right, stacked_on=[base])
        self._touch(left, stacked_on=[base])
        self._touch(left_tip, stacked_on=[left])
        self.assertEqual(self._lines(), ["!20", "  └┬ !21", "   │ └ !23", "   └ !22"])
        raw = self._raw()
        for glyph in ("└", "┬ ", "│ ", "└ "):
            self.assertIn(f"\033[{self.beacon.STATUSLINE_TREE_SGR}m{glyph}\033[0m", raw)

    def test_a_lone_stack_never_forks(self):
        base, mid, tip = _mr("site", 20), _mr("site", 21), _mr("site", 22)
        self._touch(base)
        self._touch(mid, stacked_on=[base])
        self._touch(tip, stacked_on=[mid])
        self.assertEqual(self._lines(), ["!20", "  ├ !21", "  └ !22"])

    def test_a_run_of_a_stack_keeps_one_column(self):
        mrs = [_mr("site", n) for n in range(20, 26)]
        self._touch(mrs[0])
        for below, above in zip(mrs, mrs[1:]):
            self._touch(above, stacked_on=[below])
        self.assertEqual(self._lines(), ["!20", "  ├ !21", "  ├ !22", "  ├ !23", "  ├ !24", "  └ !25"])

    def test_a_run_under_a_fork_keeps_the_forks_rail(self):
        base, left, mid, tip, right = (_mr("site", n) for n in (20, 21, 23, 24, 22))
        self._touch(base)
        self._touch(right, stacked_on=[base])
        self._touch(left, stacked_on=[base])
        self._touch(mid, stacked_on=[left])
        self._touch(tip, stacked_on=[mid])
        self.assertEqual(self._lines(), ["!20", "  └┬ !21", "   │ ├ !23", "   │ └ !24", "   └ !22"])

    def test_a_run_ends_where_its_tip_forks(self):
        base, mid, left, right = (_mr("site", n) for n in (20, 21, 22, 23))
        self._touch(base)
        self._touch(mid, stacked_on=[base])
        self._touch(right, stacked_on=[mid])
        self._touch(left, stacked_on=[mid])
        self.assertEqual(self._lines(), ["!20", "  └ !21", "    └┬ !22", "     └ !23"])

    def test_top_order_hangs_the_tree_from_the_top_of_the_stack(self):
        self._write_config({"stack_order": "top"})
        base, mid, tip = _mr("site", 20), _mr("site", 21), _mr("site", 22)
        self._touch(base)
        self._touch(mid, stacked_on=[base])
        self._touch(tip, stacked_on=[mid])
        self._touch(_mr("site", 5))
        self._touch(_mr("site", 6), waits_on=[_mr("site", 5)])
        self.assertEqual(self._lines(), ["!5", "  ↳ !6", "!22", "  ├ !21", "  └ !20"])

    def test_top_order_keeps_a_dependency_on_another_repo_above_the_stack(self):
        self._write_config({"stack_order": "top"})
        tool, s5, s14 = _mr("toolbox", 159), _mr("site", 5), _mr("skills", 14)
        s20, s21, s22 = _mr("site", 20), _mr("site", 21), _mr("site", 22)
        self._touch(tool)
        self._touch(s5, waits_on=[tool])
        self._touch(s14, waits_on=[s5])
        self._touch(s20, waits_on=[tool])
        self._touch(s21, stacked_on=[s20])
        self._touch(s22, stacked_on=[s21])
        self.assertEqual(self._lines(), ["toolbox!159", "  ↳ site!5", "    ↳ skills!14",
                                         "site!22", "  ├ !21", "  └ !20"])

    def test_top_order_leads_with_each_top_and_keeps_it_white(self):
        self._write_config({"stack_order": "top"})
        base, left, left_tip, right = _mr("site", 20), _mr("site", 21), _mr("site", 23), _mr("site", 22)
        self._touch(base)
        self._touch(right, stacked_on=[base])
        self._touch(left, stacked_on=[base])
        self._touch(left_tip, stacked_on=[left])
        self.assertEqual(self._lines(), ["!23", "  └ !21", "!22", "  └ !20"])
        raw = self._raw()
        b = self.beacon
        self.assertIn(f"\033[{b.STATUSLINE_CR_SGR}m\033]8;;{right}\a!22", raw)
        self.assertIn(f"\033[{b.STATUSLINE_CR_BLOCKED_SGR}m\033]8;;{base}\a!20", raw)

    def test_the_panel_offers_the_order_only_with_a_tree(self):
        self._touch(_mr("site", 20))
        self.assertIsNone(self.beacon._status_panel_payload()["stack_order"])
        self._touch(_gl_issue("site", 1))
        self._touch(_mr("site", 21), stacked_on=[_mr("site", 20)])
        payload = self.beacon._status_panel_payload()
        self.assertEqual(payload["stack_order"], "merge")
        self.assertIn("!20", payload["lines"][payload["stack_order_line"]])
        self._write_config({"stack_order": "top"})
        payload = self.beacon._status_panel_payload()
        self.assertEqual(payload["stack_order"], "top")
        self.assertIn("!21", payload["lines"][payload["stack_order_line"]])
        self.assertNotIn("└", payload["lines"][payload["stack_order_line"]])

    def test_the_panel_offers_no_order_for_dependencies_alone(self):
        # The order turns only stack edges: a `↳` tree reads the same either way.
        self._touch(_mr("site", 20))
        self._touch(_mr("site", 21), waits_on=[_mr("site", 20)])
        payload = self.beacon._status_panel_payload()
        self.assertIsNone(payload["stack_order"])
        self.assertIsNone(payload["stack_order_line"])

    def test_the_order_toggles_and_resets(self):
        def config(*values):
            with mock.patch("sys.stdout", new_callable=io.StringIO) as out:
                self.beacon.cmd_config(mock.Mock(setting="stack-order", values=list(values)))
            return out.getvalue()
        self.assertEqual(config().strip(), "merge")
        config("toggle")
        self.assertEqual(self.beacon._stack_order(), "top")
        config("toggle")
        self.assertEqual(self.beacon._stack_order(), "merge")
        self.assertNotIn("stack_order", json.loads(self.beacon._config_file().read_text()))
        config("top")
        config("reset")
        self.assertEqual(self.beacon._stack_order(), "merge")

    def test_a_malformed_order_reads_as_merge(self):
        self._write_config({"stack_order": "sideways"})
        self.assertEqual(self.beacon._stack_order(), "merge")

    def _write_config(self, data):
        path = self.beacon._config_file()
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(data))

    def test_a_merged_base_lifts_its_stack_a_level(self):
        self.beacon.write_state("session_started_at", "2026-10-13T09:00:00+00:00")
        base, mid, tip = _mr("site", 20), _mr("site", 21), _mr("site", 22)
        self._touch(base, state="merged", landed_at="2026-10-13T10:00:00Z")
        self._touch(mid, stacked_on=[base])
        self._touch(tip, stacked_on=[mid])
        self.assertEqual(self._lines(), ["!20 merged 🏁", "!21", "  └ !22"])

    def test_a_second_project_qualifies_every_ref(self):
        self._touch(_mr("site", 5), title="Add a settings page")
        self.assertEqual(self._lines(), ["!5 Add a settings page"])
        self._touch(_mr("lib", 9))
        self.assertEqual(self._lines(), ["lib!9 · site!5 Add a settings page"])

    def test_a_row_wholly_in_another_project_names_it(self):
        self.beacon.write_state("resolved.project_id",
                                self.beacon._project_id_from_url(_gl_issue("site", 1)))
        self._touch(_gl_issue("lib", 201))
        self.assertEqual(self._lines(), ["lib#201"])

    def test_an_ssh_remote_with_a_port_matches_its_web_urls(self):
        with mock.patch.object(self.beacon, "_project_root_at", return_value=Path("/w")), \
                mock.patch.object(self.beacon, "_origin_url_at",
                                  return_value="ssh://git@gitlab.example.com:2222/g/p.git"):
            home = self.beacon._project_full_at(Path("/w"))
        self.assertEqual(home, self.beacon._project_id_from_url("https://gitlab.example.com/g/p/-/issues/1"))

    def test_a_checkout_with_no_remote_names_a_forge_ref(self):
        self.beacon.write_state("resolved.project_id", "local:/work/ai-tools")
        self._touch(_gl_issue("lib", 201))
        self.assertEqual(self._lines(), ["lib#201"])

    def test_a_row_wholly_in_the_sessions_project_reads_bare(self):
        self.beacon.write_state("resolved.project_id",
                                self.beacon._project_id_from_url(_gl_issue("site", 1)))
        self._touch(_gl_issue("site", 201))
        self.assertEqual(self._lines(), ["#201"])

    def test_a_delivered_ref_in_another_project_qualifies_the_row(self):
        self.beacon.write_state("session_started_at", "2026-10-13T09:00:00+00:00")
        self._touch(_mr("lib", 9), state="merged", landed_at="2026-10-13T10:00:00Z")
        self._touch(_mr("site", 5))
        self.assertEqual(self._lines(), ["lib!9 merged 🏁", "site!5"])

    def test_what_waits_on_open_work_is_gray_and_keeps_its_weight(self):
        base, tip = _mr("site", 20), _mr("site", 21)
        self._touch(base)
        self._touch(tip, stacked_on=[base])
        self._touch(_gl_issue("site", 1))
        self._touch(_gl_issue("site", 2), waits_on=[_gl_issue("site", 1)])
        out = self._raw()
        b = self.beacon
        self.assertIn(f"\033[{b.STATUSLINE_CR_SGR}m\033]8;;{base}\a!20", out)
        self.assertIn(f"\033[{b.STATUSLINE_CR_BLOCKED_SGR}m\033]8;;{tip}\a!21", out)
        self.assertIn(f"  \033[{b.STATUSLINE_TREE_SGR}m└ \033[0m\033[{b.STATUSLINE_CR_BLOCKED_SGR}m",
                      out)
        self.assertIn(f"\033[{b.STATUSLINE_ISSUE_SGR}m\033]8;;{_gl_issue('site', 1)}\a#1", out)
        self.assertIn(f"\033[{b.STATUSLINE_ISSUE_BLOCKED_SGR}m\033]8;;{_gl_issue('site', 2)}\a#2",
                      out)

    def test_a_conflicting_cr_is_marked_ahead_of_its_title(self):
        self._touch(_mr("site", 5), title="Add a settings page", conflicts=True)
        self._touch(_mr("site", 6), title="Refactor", conflicts=None)
        self.assertEqual(self._lines(),
                         ["!6 Refactor · !5 ⚠ Add a settings page"])
        self.assertIn(f"\033[{self.beacon.STATUSLINE_CONFLICT_SGR}m⚠", self._raw())

    def test_a_titled_items_link_runs_through_its_title(self):
        self._touch(_mr("site", 5), title="Add a settings page", conflicts=True,
                    closes=[_gl_issue("site", 12)])
        links = [(url, re.sub(r"\x1b\[[0-9;]*m", "", label)) for url, label in
                 re.findall(r"\x1b\]8;;([^\a]+)\a(.*?)\x1b\]8;;\a", self._raw())]
        self.assertEqual(links, [(_mr("site", 5), "!5 ⚠ Add a settings page"),
                                 (_gl_issue("site", 12), "#12")])

    def test_the_conflict_mark_outlasts_the_title_when_fitted(self):
        self._touch(_mr("site", 5), title="C" * 80, conflicts=True)
        self.assertEqual(self._lines(columns=12), ["!5 ⚠"])

    def test_an_indented_line_does_not_start_with_whitespace(self):
        # Claude Code strips a row's leading whitespace; the indent has to
        # follow something that isn't.
        self._touch(_mr("site", 1))
        self._touch(_mr("site", 2), waits_on=[_mr("site", 1)])
        rows = self._raw().rstrip("\n").split("\n")
        self.assertTrue(rows[1].startswith(self.beacon.STATUSLINE_INDENT_GUARD + "  "))
        self.assertFalse(any(row[:1].isspace() for row in rows))

    def test_a_tree_line_is_fitted_with_its_indent(self):
        self._touch(_mr("site", 1))
        self._touch(_mr("site", 2), title="C" * 80, waits_on=[_mr("site", 1)])
        line = self._lines(columns=40)[1]
        self.assertTrue(line.startswith("  ↳ !2 C"))
        self.assertLessEqual(self.beacon._visible_width(line), 40)


class LinksExpansion(BeaconTest):
    """STATUS-03 *Expansion*: one hop out from each issue the session put on
    the row, never displacing what the session touched itself."""

    def setUp(self):
        super().setUp()
        landed = mock.patch.object(self.beacon, "_tack_landed_urls", return_value=set())
        landed.start()
        self.addCleanup(landed.stop)

    def _record(self, url, expanded=False):
        self.beacon._record_deliverable(self.beacon._deliverable_suffix(url), url,
                                        self.beacon._project_id_from_url(url), expanded=expanded)

    def _urls(self):
        return [e["url"] for e in self.beacon.read_state_json("deliverables", [])]

    def test_an_issue_brings_its_links_onto_the_row(self):
        issue, cr = _gl_issue("site", 12), _mr("site", 5)
        self._record(issue)
        self.beacon._update_links(issue, expand=[cr])
        self.beacon._expand_linked_items()
        self.assertEqual(self._urls(), [cr, issue])

    def test_expansion_is_one_hop(self):
        issue, other, further = _gl_issue("site", 1), _gl_issue("site", 2), _gl_issue("site", 3)
        self._record(issue)
        self.beacon._update_links(issue, expand=[other])
        self.beacon._update_links(other, expand=[further])
        self.beacon._expand_linked_items()
        self.beacon._expand_linked_items()
        self.assertEqual(self._urls(), [other, issue])

    def test_expansion_never_evicts_a_direct_entry(self):
        issue = _gl_issue("site", 1)
        self._record(issue)
        self.beacon._update_links(issue, expand=[_mr("site", n) for n in range(100, 125)])
        self.beacon._expand_linked_items()
        urls = self._urls()
        self.assertEqual(len(urls), self.beacon.DELIVERABLES_MAX)
        self.assertEqual(urls[-1], issue)

    def test_a_direct_entry_evicts_the_oldest_expanded_one(self):
        directs = [_mr("site", n) for n in range(1, self.beacon.DELIVERABLES_MAX)]
        first, second = _gl_issue("site", 50), _gl_issue("site", 51)
        for url in directs:
            self._record(url)
        self._record(first, expanded=True)
        self._record(second, expanded=True)
        self.assertEqual(self._urls(), [second, *directs])
        self._record(_mr("site", 99))
        self.assertEqual(self._urls(), [*directs, _mr("site", 99)])

    def test_no_room_left_by_direct_entries_adds_nothing(self):
        for n in range(self.beacon.DELIVERABLES_MAX):
            self._record(_mr("site", n))
        self._record(_gl_issue("site", 1), expanded=True)
        self.assertNotIn(_gl_issue("site", 1), self._urls())
        self.assertEqual(self.beacon.read_state_json("deliverables.expanded", []), [])

    def test_a_direct_record_replaces_the_other_spelling_of_an_issue(self):
        direct = _gl_issue("site", 3)
        work_item = direct.replace("/-/issues/", "/-/work_items/")
        self._record(work_item, expanded=True)
        self._record(direct)
        self.assertEqual(self._urls(), [direct])
        self.assertEqual(self.beacon.read_state_json("deliverables.expanded", []), [])

    def test_an_expanded_record_does_not_reorder_a_direct_entry(self):
        a, b = _gl_issue("site", 1), _mr("site", 5)
        self._record(b)
        self._record(a)
        self._record(b, expanded=True)
        self.assertEqual(self._urls(), [b, a])
        self.assertEqual(self.beacon.read_state_json("deliverables.expanded", []), [])

    def test_touching_an_expanded_entry_makes_it_direct(self):
        issue, other, further = _gl_issue("site", 1), _gl_issue("site", 2), _gl_issue("site", 3)
        self._record(issue)
        self.beacon._update_links(issue, expand=[other])
        self.beacon._update_links(other, expand=[further])
        self.beacon._expand_linked_items()
        self._record(other)
        self.beacon._expand_linked_items()
        self.assertIn(further, self._urls())

    def test_a_dropped_link_stays_off(self):
        issue, cr = _gl_issue("site", 12), _mr("site", 5)
        self._record(issue)
        self.beacon._update_links(issue, expand=[cr])
        self.beacon.write_state("deliverables.dropped", json.dumps([cr]))
        self.beacon._expand_linked_items()
        self.assertEqual(self._urls(), [issue])

    def test_a_dropped_issue_stays_off_under_its_other_spelling(self):
        issue, dropped = _gl_issue("site", 12), _gl_issue("site", 4)
        self._record(issue)
        self.beacon.write_state("deliverables.dropped", json.dumps([dropped]))
        self.beacon._update_links(issue, expand=[dropped.replace("/-/issues/", "/-/work_items/")])
        self.beacon._expand_linked_items()
        self.assertEqual(self._urls(), [issue])

    def test_fresh_start_drops_the_forge_records(self):
        self._record(_gl_issue("site", 1), expanded=True)
        self.beacon._update_links(_gl_issue("site", 1), title="x")
        self.beacon._wipe_session_for_fresh_start()
        self.assertEqual(self.beacon._read_links(), {})
        self.assertEqual(self.beacon.read_state_json("deliverables.expanded", []), [])


class StackExpansion(BeaconTest):
    """STATUS-03 *Expansion*, stacks: a CR the session touched brings the
    open CRs it is stacked on, down to the bottom of the stack, so the row draws
    the whole tree rather than the top of it."""

    def setUp(self):
        super().setUp()
        landed = mock.patch.object(self.beacon, "_tack_landed_urls", return_value=set())
        landed.start()
        self.addCleanup(landed.stop)

    def _touch(self, url):
        self.beacon._record_deliverable(self.beacon._deliverable_suffix(url), url,
                                        self.beacon._project_id_from_url(url))

    def _stack(self, *numbers):
        """Records a stack bottom first: each MR is stacked on the one before."""
        mrs = [_mr("site", n) for n in numbers]
        self.beacon._update_links(mrs[0], state="open", stacked_on=[])
        for below, above in zip(mrs, mrs[1:]):
            self.beacon._update_links(above, state="open", stacked_on=[below])
        return mrs

    def _urls(self):
        return [e["url"] for e in self.beacon.read_state_json("deliverables", [])]

    def _lines(self):
        buf = io.StringIO()
        with mock.patch.object(self.beacon.sys, "stdin", io.StringIO("{}")), \
             contextlib.redirect_stdout(buf):
            sys.stdout.write("".join(line + "\n" for line in self.beacon._status_lines()))
        plain = re.sub(r"\x1b\]8;;[^\a]*\a|\x1b\[[0-9;]*m", "", buf.getvalue())
        return [line.replace(self.beacon.STATUSLINE_INDENT_GUARD, "")
                for line in plain.rstrip("\n").split("\n")]

    def test_a_chain_deeper_than_one_hop_joins_and_draws_as_a_tree(self):
        bottom, b, c, top = self._stack(3, 4, 5, 6)
        self._touch(top)
        self.beacon._expand_linked_items()
        self.assertEqual(self._urls(), [bottom, b, c, top])
        self.assertEqual(self._lines(), ["!3", "  ├ !4", "  ├ !5", "  └ !6"])

    def test_a_base_learned_later_is_placed_under_the_nearer_one(self):
        top, near, far = _mr("site", 6), _mr("site", 5), _mr("site", 4)
        self.beacon._update_links(top, state="open", stacked_on=[near])
        self._touch(top)
        self.beacon._expand_linked_items()
        self.beacon._update_links(near, state="open", stacked_on=[far])
        self.beacon._expand_linked_items()
        self.assertEqual(self._urls(), [far, near, top])

    def test_a_settled_row_records_nothing(self):
        mrs = self._stack(3, 4, 5)
        self._touch(mrs[-1])
        self.beacon._expand_linked_items()
        with mock.patch.object(self.beacon, "_record_deliverable") as record:
            self.beacon._expand_linked_items()
        record.assert_not_called()

    def test_the_cap_keeps_the_bases_nearest_the_session_cr(self):
        mrs = self._stack(1, 2, 3, 4, 5)
        for n in range(self.beacon.DELIVERABLES_MAX - 3):
            self._touch(_gl_issue("site", 100 + n))
        self._touch(mrs[-1])
        self.beacon._expand_linked_items()
        urls = self._urls()
        self.assertEqual(len(urls), self.beacon.DELIVERABLES_MAX)
        self.assertEqual(urls[:2], [mrs[2], mrs[3]])
        self.assertNotIn(mrs[0], urls)
        self.assertNotIn(mrs[1], urls)
        self.assertNotIn(mrs[0], self.beacon._stale_link_urls(),
                         "a base past the cap costs no forge read")

    def test_a_direct_entry_evicts_the_farthest_base(self):
        mrs = self._stack(1, 2, 3, 4)
        for n in range(self.beacon.DELIVERABLES_MAX - 4):
            self._touch(_gl_issue("site", 100 + n))
        self._touch(mrs[-1])
        self.beacon._expand_linked_items()
        self.assertEqual(self._urls()[:3], mrs[:3])
        self._touch(_gl_issue("site", 99))
        self.beacon._expand_linked_items()
        self.assertEqual(self._urls()[:2], mrs[1:3])
        self.assertNotIn(mrs[0], self._urls())

    def test_a_merged_base_ends_the_walk(self):
        far, merged, top = self._stack(3, 4, 5)
        self.beacon._update_links(merged, state="merged", landed_at="2026-10-13T10:00:00Z")
        self._touch(top)
        self.beacon._expand_linked_items()
        self.assertEqual(self._urls(), [top])
        self.assertNotIn(far, self.beacon._stale_link_urls())

    def test_a_dropped_base_stays_off_and_ends_the_walk(self):
        far, dropped, top = self._stack(3, 4, 5)
        self.beacon.write_state("deliverables.dropped", json.dumps([dropped]))
        self._touch(top)
        self.beacon._expand_linked_items()
        self.assertEqual(self._urls(), [top])

    def test_only_a_directly_touched_cr_brings_its_stack(self):
        issue = _gl_issue("site", 1)
        base, cr = self._stack(4, 5)
        self._touch(issue)
        self.beacon._update_links(issue, expand=[cr])
        self.beacon._expand_linked_items()
        self.assertEqual(self._urls(), [cr, issue])

    def test_the_refresher_reads_the_next_base_down(self):
        top, unread = _mr("site", 6), _mr("site", 5)
        self.beacon._update_links(top, state="open", stacked_on=[unread],
                                  fetched_at=datetime.now().astimezone().isoformat())
        self._touch(top)
        self.assertEqual(self.beacon._stale_link_urls(), [unread])


class RefreshLinks(BeaconTest):
    """`refresh-links` reads each open item's forge record through `gh`/`glab`,
    off the hook path, and records what it couldn't read rather than an empty
    answer."""

    def setUp(self):
        super().setUp()
        landed = mock.patch.object(self.beacon, "_tack_landed_urls", return_value=set())
        landed.start()
        self.addCleanup(landed.stop)

    def _record(self, url):
        self.beacon._record_deliverable(self.beacon._deliverable_suffix(url), url,
                                        self.beacon._project_id_from_url(url))

    def _refresh(self, responses):
        calls = []

        def forge(argv):
            calls.append(argv)
            for needle, answer in responses.items():
                if needle in " ".join(argv):
                    if isinstance(answer, Exception):
                        raise answer
                    return answer
            raise AssertionError(f"unexpected forge call: {argv}")

        with mock.patch.object(self.beacon, "_forge_json", side_effect=forge):
            self.beacon.cmd_refresh_links(self.beacon.argparse.Namespace(session=None))
        return calls

    def test_a_gitlab_mr_records_title_closes_and_waits(self):
        url = _mr("site", 5)
        self._record(url)
        calls = self._refresh({
            "merge_requests/5/closes_issues": [{"web_url": _gl_issue("site", 12)}],
            "merge_requests/5/blocks": [{"blocking_merge_request": {"web_url": _mr("lib", 9)}}],
            "merge_requests/5": {"title": "Add a settings page"},
        })
        record = self.beacon._read_links()[url]
        self.assertEqual(record["title"], "Add a settings page")
        self.assertEqual(record["closes"], [_gl_issue("site", 12)])
        self.assertEqual(record["waits_on"], [_mr("lib", 9)])
        self.assertIn("projects/acme%2Fsite/merge_requests/5", calls[0])
        self.assertIn("gl.test", calls[0])

    def test_a_gitlab_issue_and_what_it_expands_to_are_read_in_one_run(self):
        issue, cr, blocker = _gl_issue("site", 12), _mr("site", 5), _gl_issue("site", 3)
        self._record(issue)
        self._refresh({
            "issues/12/links": [{"web_url": blocker, "link_type": "is_blocked_by",
                                 "state": "opened"}],
            "issues/12/closed_by": [{"web_url": cr, "state": "opened"}],
            "issues/12": {"title": "Settings", "description": "Refs !7\n\n## Context"},
            "issues/3/links": [], "issues/3/closed_by": [], "issues/3": {"title": "Blocker"},
            "merge_requests/5/closes_issues": [{"web_url": issue}],
            "merge_requests/5/blocks": [],
            "merge_requests/5": {"title": "Add a settings page"},
            "merge_requests/7/closes_issues": [], "merge_requests/7/blocks": [],
            "merge_requests/7": {"title": "Refactor"},
        })
        links = self.beacon._read_links()
        self.assertEqual(links[issue]["waits_on"], [blocker])
        self.assertEqual(links[issue]["expand"], [cr, blocker, _mr("site", 7)])
        self.assertEqual(links[cr]["title"], "Add a settings page")
        self.assertEqual(links[_mr("site", 7)]["title"], "Refactor")
        self.assertEqual([e["url"] for e in self.beacon.read_state_json("deliverables", [])],
                         [issue])

    def test_a_merged_or_closed_link_does_not_expand(self):
        issue = _gl_issue("site", 12)
        self._record(issue)
        self._refresh({
            "issues/12/links": [{"web_url": _gl_issue("site", 3), "link_type": "relates_to",
                                 "state": "closed"}],
            "issues/12/closed_by": [{"web_url": _mr("site", 5), "state": "merged"}],
            "issues/12": {"title": "Settings", "description": ""},
        })
        self.assertEqual(self.beacon._read_links()[issue]["expand"], [])

    def test_a_merged_github_pr_does_not_expand(self):
        issue = "https://github.com/acme/widgets/issues/7"
        self._record(issue)
        self._refresh({
            "blockedBy": {"data": {"repository": {"issue": {
                "blockedBy": {"nodes": [{"url": "https://github.com/acme/widgets/issues/3",
                                         "state": "OPEN"}]},
                "blocking": {"nodes": [{"url": "https://github.com/acme/widgets/issues/4",
                                        "state": "CLOSED"}]}}}}},
            "graphql": {"data": {"repository": {"issueOrPullRequest": {
                "__typename": "Issue", "title": "Drawer", "body": "",
                "closedByPullRequestsReferences": {"nodes": [
                    {"url": "https://github.com/acme/widgets/pull/9", "state": "MERGED"}]}}}}}})
        record = self.beacon._read_links()[issue]
        self.assertEqual(record["expand"], ["https://github.com/acme/widgets/issues/3"])
        self.assertEqual(record["waits_on"], ["https://github.com/acme/widgets/issues/3"])

    def test_a_forge_without_mr_dependencies_still_records_title_and_closes(self):
        url = _mr("site", 5)
        self._record(url)
        self._refresh({
            "merge_requests/5/closes_issues": [{"web_url": _gl_issue("site", 12)}],
            "merge_requests/5/blocks": self.beacon.ForgeError("glab exited 1: 403 Forbidden"),
            "merge_requests/5": {"title": "Add a settings page"},
        })
        record = self.beacon._read_links()[url]
        self.assertEqual(record["title"], "Add a settings page")
        self.assertEqual(record["closes"], [_gl_issue("site", 12)])
        self.assertNotIn("waits_on", record)
        self.assertIn("403", record["error"])
        self.assertEqual(self.beacon.read_error_log()[-1]["op"], "links")

    def test_a_forge_without_issue_dependencies_still_records_title_and_expansion(self):
        issue = "https://github.com/acme/widgets/issues/7"
        self._record(issue)
        self._refresh({
            "blockedBy": self.beacon.ForgeError("gh exited 1: Field 'blockedBy' doesn't exist"),
            "graphql": {"data": {"repository": {"issueOrPullRequest": {
                "__typename": "Issue", "title": "Drawer", "body": "",
                "closedByPullRequestsReferences": {"nodes": [
                    {"url": "https://github.com/acme/widgets/pull/9", "state": "OPEN"}]}}}}}})
        record = self.beacon._read_links()[issue]
        self.assertEqual(record["title"], "Drawer")
        self.assertEqual(record["expand"], ["https://github.com/acme/widgets/pull/9"])
        self.assertNotIn("waits_on", record)
        self.assertIn("blockedBy", record["error"])

    def test_a_github_pr_reads_dependencies_from_the_issues_api(self):
        url = "https://github.com/acme/widgets/pull/42"
        self._record(url)
        calls = self._refresh({
            "graphql": {"data": {"repository": {"issueOrPullRequest": {
                "__typename": "PullRequest", "title": "Rework the drawer",
                "closingIssuesReferences": {"nodes": [{"url": "https://github.com/acme/widgets/issues/7"}]}}}}},
            "dependencies/blocked_by": [{"html_url": "https://github.com/acme/lib/pull/3"}],
        })
        record = self.beacon._read_links()[url]
        self.assertEqual(record["title"], "Rework the drawer")
        self.assertEqual(record["closes"], ["https://github.com/acme/widgets/issues/7"])
        self.assertEqual(record["waits_on"], ["https://github.com/acme/lib/pull/3"])
        self.assertNotIn("--hostname", calls[0])

    def test_a_merged_gitlab_mr_records_its_state_and_when(self):
        url = _mr("site", 5)
        self._record(url)
        self._refresh({"merge_requests/5/closes_issues": [], "merge_requests/5/blocks": [],
                       "merge_requests/5": {"title": "x", "state": "merged",
                                            "merged_at": "2026-10-13T10:00:00.000Z"}})
        record = self.beacon._read_links()[url]
        self.assertEqual(record["state"], "merged")
        self.assertEqual(record["landed_at"], "2026-10-13T10:00:00.000Z")

    def test_a_locked_gitlab_mr_is_still_open(self):
        url = _mr("site", 5)
        self._record(url)
        self._refresh({"merge_requests/5/closes_issues": [], "merge_requests/5/blocks": [],
                       "merge_requests/5": {"title": "x", "state": "locked"}})
        self.assertEqual(self.beacon._read_links()[url]["state"], "open")

    def test_a_merged_github_pr_records_its_state_and_when(self):
        url = "https://github.com/acme/widgets/pull/42"
        self._record(url)
        self._refresh({
            "graphql": {"data": {"repository": {"issueOrPullRequest": {
                "__typename": "PullRequest", "title": "Rework the drawer", "state": "MERGED",
                "mergedAt": "2026-10-13T10:00:00Z", "closedAt": "2026-10-13T10:00:00Z",
                "closingIssuesReferences": {"nodes": []}}}}},
            "dependencies/blocked_by": [],
        })
        record = self.beacon._read_links()[url]
        self.assertEqual((record["state"], record["landed_at"]), ("merged", "2026-10-13T10:00:00Z"))

    def test_an_unreadable_landed_stamp_is_dropped(self):
        url = _mr("site", 5)
        self._record(url)
        self._refresh({"merge_requests/5/closes_issues": [], "merge_requests/5/blocks": [],
                       "merge_requests/5": {"title": "x", "state": "closed", "closed_at": "soon"}})
        self.assertEqual(self.beacon._read_links()[url]["landed_at"], "")

    def test_a_github_pr_records_the_open_pr_it_is_stacked_on(self):
        url = "https://github.com/acme/widgets/pull/42"
        self._record(url)
        self._refresh({
            "graphql": {"data": {"repository": {
                "defaultBranchRef": {"name": "main"},
                "issueOrPullRequest": {
                    "__typename": "PullRequest", "title": "x", "state": "OPEN",
                    "baseRefName": "drawer-base",
                    "baseRef": {"associatedPullRequests": {"nodes": [
                        {"url": "https://github.com/acme/widgets/pull/41"}]}},
                    "closingIssuesReferences": {"nodes": []}}}}},
            "dependencies/blocked_by": [],
        })
        self.assertEqual(self.beacon._read_links()[url]["stacked_on"],
                         ["https://github.com/acme/widgets/pull/41"])

    def test_a_github_pr_into_the_default_branch_stacks_on_nothing(self):
        url = "https://github.com/acme/widgets/pull/42"
        self._record(url)
        self._refresh({
            "graphql": {"data": {"repository": {
                "defaultBranchRef": {"name": "main"},
                "issueOrPullRequest": {
                    "__typename": "PullRequest", "title": "x", "state": "OPEN",
                    "baseRefName": "main",
                    "baseRef": {"associatedPullRequests": {"nodes": [
                        {"url": "https://github.com/acme/widgets/pull/1"}]}},
                    "closingIssuesReferences": {"nodes": []}}}}},
            "dependencies/blocked_by": [],
        })
        self.assertEqual(self.beacon._read_links()[url]["stacked_on"], [])

    def test_a_gitlab_mr_records_the_open_mr_whose_head_is_its_target(self):
        url = _mr("site", 5)
        self._record(url)
        calls = self._refresh({
            "merge_requests?source_branch=feat%2Fbase&state=opened":
                [{"web_url": _mr("site", 4), "source_project_id": 7}],
            "merge_requests/5/closes_issues": [], "merge_requests/5/blocks": [],
            "merge_requests/5": {"title": "x", "state": "opened", "target_branch": "feat/base",
                                 "target_project_id": 7},
            "projects/acme%2Fsite": {"default_branch": "main"},
        })
        self.assertEqual(self.beacon._read_links()[url]["stacked_on"], [_mr("site", 4)])
        self.assertTrue(any("source_branch=feat%2Fbase" in " ".join(c) for c in calls))

    def test_a_gitlab_fork_mr_sharing_the_branch_name_is_no_stack_base(self):
        url = _mr("site", 5)
        self._record(url)
        calls = self._refresh({
            "merge_requests?source_branch=feat%2Fbase&state=opened":
                [{"web_url": _mr("site", 4), "source_project_id": 99}],
            "merge_requests/5/closes_issues": [], "merge_requests/5/blocks": [],
            "merge_requests/5": {"title": "x", "state": "opened", "target_branch": "feat/base",
                                 "target_project_id": 7},
        })
        self.assertEqual(self.beacon._read_links()[url]["stacked_on"], [])
        self.assertFalse(any(c[-1] == "projects/acme%2Fsite" for c in calls))

    def test_a_gitlab_mr_into_the_default_branch_stacks_on_nothing(self):
        url = _mr("site", 5)
        self._record(url)
        self._refresh({
            "merge_requests?source_branch=main&state=opened":
                [{"web_url": _mr("site", 4), "source_project_id": 7}],
            "merge_requests/5/closes_issues": [], "merge_requests/5/blocks": [],
            "merge_requests/5": {"title": "x", "state": "opened", "target_branch": "main",
                                 "target_project_id": 7},
            "projects/acme%2Fsite": {"default_branch": "main"},
        })
        self.assertEqual(self.beacon._read_links()[url]["stacked_on"], [])

    def _github_pr(self, mergeable, state="OPEN"):
        url = "https://github.com/acme/widgets/pull/42"
        self._record(url)
        self._refresh({
            "graphql": {"data": {"repository": {"issueOrPullRequest": {
                "__typename": "PullRequest", "title": "x", "state": state,
                "mergeable": mergeable, "closingIssuesReferences": {"nodes": []}}}}},
            "dependencies/blocked_by": [],
        })
        return self.beacon._read_links()[url]

    def test_a_conflicting_github_pr_records_its_conflicts(self):
        self.assertIs(self._github_pr("CONFLICTING")["conflicts"], True)

    def test_a_mergeable_github_pr_records_no_conflicts(self):
        self.assertIs(self._github_pr("MERGEABLE")["conflicts"], False)

    def test_an_unknown_github_mergeability_clears_what_was_known(self):
        self.beacon._update_links("https://github.com/acme/widgets/pull/42", conflicts=True)
        self.assertIsNone(self._github_pr("UNKNOWN")["conflicts"])

    def test_a_merged_github_pr_records_no_mergeability(self):
        self.assertNotIn("conflicts", self._github_pr("UNKNOWN", state="MERGED"))

    def _gitlab_mr(self, **mr):
        url = _mr("site", 5)
        self._record(url)
        self._refresh({"merge_requests/5/closes_issues": [], "merge_requests/5/blocks": [],
                       "merge_requests/5": {"title": "x", "state": "opened", **mr}})
        return self.beacon._read_links()[url]

    def test_a_conflicting_gitlab_mr_records_its_conflicts(self):
        record = self._gitlab_mr(has_conflicts=True, detailed_merge_status="conflict")
        self.assertIs(record["conflicts"], True)

    def test_a_gitlab_mr_still_being_checked_records_unknown(self):
        record = self._gitlab_mr(has_conflicts=False, detailed_merge_status="checking")
        self.assertIsNone(record["conflicts"])

    def test_a_change_in_a_tree_rereads_the_rest_of_it(self):
        base, tip, other = _mr("site", 4), _mr("site", 5), _mr("site", 9)
        fresh = datetime.now().astimezone().isoformat()
        for url in (base, tip, other):
            self._record(url)
        self.beacon._update_links(base, state="open", fetched_at="2020-01-01T00:00:00+00:00")
        self.beacon._update_links(tip, state="open", stacked_on=[base], fetched_at=fresh)
        self.beacon._update_links(other, state="open", fetched_at=fresh)
        calls = self._refresh({
            "merge_requests/4/closes_issues": [], "merge_requests/4/blocks": [],
            "merge_requests/4": {"title": "base", "state": "merged",
                                 "merged_at": "2026-10-13T10:00:00Z"},
            "merge_requests/5/closes_issues": [], "merge_requests/5/blocks": [],
            "merge_requests?source_branch=main": [],
            "merge_requests/5": {"title": "tip", "state": "opened", "target_branch": "main"},
        })
        read = {c[-1].split("/merge_requests")[1] for c in calls}
        self.assertIn("/5", read)
        self.assertNotIn("/9", read)
        self.assertEqual(self.beacon._read_links()[tip]["stacked_on"], [])

    def test_a_first_read_rereads_no_neighbour(self):
        base, tip = _mr("site", 4), _mr("site", 5)
        fresh = datetime.now().astimezone().isoformat()
        self._record(base)
        self._record(tip)
        self.beacon._update_links(tip, stacked_on=[base], fetched_at=fresh)
        calls = self._refresh({
            "merge_requests/4/closes_issues": [], "merge_requests/4/blocks": [],
            "merge_requests/4": {"title": "base", "state": "opened"},
        })
        self.assertEqual(len(calls), 3)

    def test_a_forge_failure_is_logged_and_recorded_not_emptied(self):
        url = _mr("site", 5)
        self._record(url)
        self.beacon._update_links(url, title="Announced title")
        self._refresh({"merge_requests/5": self.beacon.ForgeError("glab exited 1: 401")})
        record = self.beacon._read_links()[url]
        self.assertEqual(record["title"], "Announced title")
        self.assertIn("401", record["error"])
        self.assertTrue(record["fetched_at"])
        self.assertEqual(self.beacon.read_error_log()[-1]["op"], "links")

    def test_a_forge_title_is_made_display_safe(self):
        url = _mr("site", 5)
        self._record(url)
        self._refresh({"merge_requests/5/closes_issues": [], "merge_requests/5/blocks": [],
                       "merge_requests/5": {"title": "evil\x1b]8;;x\atitle"}})
        self.assertEqual(self.beacon._read_links()[url]["title"], "evil]8;;xtitle")

    def test_a_fresh_record_is_not_read_again(self):
        url = _mr("site", 5)
        self._record(url)
        self.beacon._update_links(url, fetched_at=datetime.now().astimezone().isoformat())
        self.assertEqual(self._refresh({}), [])

    def test_an_aged_record_is_read_again(self):
        url = _mr("site", 5)
        self._record(url)
        self.beacon._update_links(url, fetched_at="2020-01-01T00:00:00+00:00")
        self.assertEqual(self.beacon._stale_link_urls(), [url])

    def test_a_held_lock_skips_the_run(self):
        self._record(_mr("site", 5))
        self.beacon._mkdir_private(self.beacon.CACHE_DIR)
        self.beacon._links_lock_path().write_text("")
        self.assertEqual(self._refresh({}), [])

    def test_an_announced_cr_is_titled_and_marked_for_a_fresh_read(self):
        url = _mr("site", 5)
        self.beacon._update_links(url, fetched_at=datetime.now().astimezone().isoformat())
        with mock.patch.object(self.beacon, "find_project_root", return_value=Path("/x")), \
             mock.patch.object(self.beacon, "_publish_announced_link"):
            self.beacon._record_announced_cr({"cwd": "/x"}, {"uri": url, "title": "Add a page"})
        record = self.beacon._read_links()[url]
        self.assertEqual(record["title"], "Add a page")
        self.assertEqual(record["fetched_at"], "")


class LeadingRefs(BeaconTest):
    """The `Refs` / `Closes` lines an issue description opens with."""

    def _refs(self, text, forge="gitlab"):
        origin = GL if forge == "gitlab" else "https://github.com"
        project = f"{origin}/acme/site"
        return self.beacon._leading_ref_urls(text, forge, origin, project)

    def test_gitlab_refs_resolve_against_the_project(self):
        self.assertEqual(self._refs("Refs #3, !4, acme/lib#5\nCloses lib!6"),
                         [_gl_issue("site", 3), _mr("site", 4),
                          f"{GL}/acme/lib/-/issues/5", f"{GL}/acme/lib/-/merge_requests/6"])

    def test_a_full_url_is_kept(self):
        self.assertEqual(self._refs(f"Refs: {_mr('lib', 9)}."), [_mr("lib", 9)])

    def test_github_refs_resolve_to_issue_urls(self):
        self.assertEqual(self._refs("Fixes #3 and acme/lib#4", forge="github"),
                         ["https://github.com/acme/site/issues/3",
                          "https://github.com/acme/lib/issues/4"])

    def test_only_the_opening_lines_count(self):
        self.assertEqual(self._refs("## Context\n\nRefs #3"), [])
        self.assertEqual(self._refs("\n\nRefs #3\nSome prose that mentions #4"),
                         [_gl_issue("site", 3)])


class SpawnLinksRefresh(unittest.TestCase):
    """The detached refresher starts only when the row has something to read
    and no other run holds the lock."""

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.beacon = _load_beacon(Path(self._tmp.name))
        landed = mock.patch.object(self.beacon, "_tack_landed_urls", return_value=set())
        landed.start()
        self.addCleanup(landed.stop)

    def _spawn(self):
        with mock.patch.object(self.beacon.subprocess, "Popen") as popen:
            self.beacon._spawn_links_refresh()
        return popen

    def test_nothing_to_read_spawns_nothing(self):
        self._spawn().assert_not_called()

    def test_a_stale_item_spawns_a_detached_refresh_for_this_session(self):
        url = _mr("site", 5)
        self.beacon._record_deliverable("!5", url, "gl.test:acme/site")
        popen = self._spawn()
        argv = popen.call_args.args[0]
        self.assertEqual(argv[-3:], ["refresh-links", "--session", self.beacon.session_hash()])
        self.assertTrue(popen.call_args.kwargs["start_new_session"])

    def test_a_held_lock_spawns_nothing(self):
        self.beacon._record_deliverable("!5", _mr("site", 5), "gl.test:acme/site")
        self.beacon._mkdir_private(self.beacon.CACHE_DIR)
        self.beacon._links_lock_path().write_text("")
        self._spawn().assert_not_called()


class ReviewFeatureRemoved(BeaconTest):
    """CMD-16 retired: the branch-review subcommand goes with its chip. Reviewing
    a diff is a job other tools own; beacon's is reporting session state."""

    def test_review_is_not_a_subcommand(self):
        with self.assertRaises(SystemExit):
            self.beacon._build_parser().parse_args(["review"])

    def test_review_entry_points_are_gone(self):
        for name in ("cmd_review", "_anchor_review_script", "_working_tree_dirty"):
            self.assertFalse(hasattr(self.beacon, name), f"{name} should be removed")

    def test_completions_do_not_offer_review(self):
        self.assertNotIn("'review:", self.beacon.ZSH_COMPLETION)


class PruneCollectsCacheFiles(BeaconTest):
    """WIP-06: prune sweeps the per-pane cache files, not just state. They key on
    the pane GUID while state keys on the hash — a one-way SHA-1 of that GUID —
    so the sweep goes by mtime. Before this, the cache grew a file per pane ever
    opened and nothing ever collected them."""

    OLD = 1_600_000_000.0

    def _seed(self):
        cd = self.beacon.CACHE_DIR
        cd.mkdir(parents=True, exist_ok=True)
        for name in ("cwd-STALE-GUID.txt", "engaged-STALE-GUID", "url-STALE-GUID.txt",
                     "cwd-FRESH-GUID.txt", "engaged-FRESH-GUID"):
            (cd / name).write_text("/some/path\n")
        for name in ("cwd-STALE-GUID.txt", "engaged-STALE-GUID", "url-STALE-GUID.txt"):
            os.utime(cd / name, (self.OLD, self.OLD))
        return cd

    def _prune(self):
        self.beacon.cmd_prune(self.beacon.argparse.Namespace(keep="30d"))

    def test_idle_cache_files_are_removed_and_recent_ones_kept(self):
        cd = self._seed()
        self._prune()
        self.assertFalse((cd / "cwd-STALE-GUID.txt").exists())
        self.assertFalse((cd / "engaged-STALE-GUID").exists())
        self.assertTrue((cd / "cwd-FRESH-GUID.txt").exists())
        self.assertTrue((cd / "engaged-FRESH-GUID").exists())

    def test_retired_url_handoff_files_are_collected(self):
        # No writer creates these since 2.0 moved `↖ web` to click-time
        # resolution, so every one on disk is a leftover no code reads.
        cd = self._seed()
        self._prune()
        self.assertFalse((cd / "url-STALE-GUID.txt").exists())

    def test_current_pane_is_kept_however_stale_its_files_look(self):
        # Mirrors the state sweep's current-session protection: collecting the
        # live pane's engagement marker would tell the shell it is unengaged and
        # let it clobber the name the plugin owns (BADGE-14, TITLE-04).
        cd = self._seed()
        for name in ("cwd-MINE.txt", "engaged-MINE"):
            (cd / name).write_text("")
            os.utime(cd / name, (self.OLD, self.OLD))
        with mock.patch.object(self.beacon, "_iterm_cache_key", return_value="MINE"):
            self._prune()
        self.assertTrue((cd / "cwd-MINE.txt").exists())
        self.assertTrue((cd / "engaged-MINE").exists())
        self.assertFalse((cd / "engaged-STALE-GUID").exists())

    def test_unrelated_cache_entries_are_left_alone(self):
        cd = self._seed()
        other = cd / "something-else.json"
        other.write_text("{}")
        os.utime(other, (self.OLD, self.OLD))
        self._prune()
        self.assertTrue(other.exists(),
                        "the sweep is scoped to the two per-pane filename shapes")


@unittest.skipIf(sys.platform == "win32",
                 "POSIX mode bits: Windows chmod sets only the read-only flag")
class StateFilePermissions(BeaconTest):
    """Everything beacon writes under DATA_DIR is owner-only. The state files
    carry `latest_turn` / `latest_turn_full` — the user's prompts and the
    agent's replies — so the process umask is the wrong thing to decide who can
    read them.

    Windows has no umask and no POSIX mode to assert: chmod there sets only the
    read-only flag, so every path reads back 0o666 / 0o777 whatever beacon
    passed. Access is an ACL question on that platform, which is why this class
    is POSIX-only — the finding it guards against, a second local account
    reading turn text out of a 0755 home, is a POSIX one.
    `BinaryWritesSurviveTheOpener` covers what `_open_private` still owes
    Windows."""

    def _mode(self, path):
        return stat.S_IMODE(Path(path).stat().st_mode)

    def test_state_dir_and_files_are_owner_only_under_a_permissive_umask(self):
        # umask(0) rather than the ambient one: otherwise the assertion passes
        # on the runner's umask rather than on anything the code does.
        old = os.umask(0)
        self.addCleanup(os.umask, old)
        self.beacon.write_state("task", "ship it")
        self.assertEqual(self._mode(self.beacon.STATE_DIR), 0o700)
        self.assertEqual(self._mode(self.beacon._state_path("task")), 0o600)

    def test_a_file_written_before_this_is_corrected_on_the_next_write(self):
        # An install predating the tightening keeps 0o644 for the life of the
        # file otherwise: `open`'s mode argument applies only at creation.
        self.beacon.write_state("task", "first")
        path = self.beacon._state_path("task")
        os.chmod(path, 0o644)
        self.beacon.write_state("task", "second")
        self.assertEqual(self._mode(path), 0o600)
        self.assertEqual(self.beacon.read_state("task"), "second")

    def test_a_widened_state_dir_is_corrected(self):
        self.beacon.write_state("task", "first")
        os.chmod(self.beacon.STATE_DIR, 0o755)
        self.beacon.write_state("task", "second")
        self.assertEqual(self._mode(self.beacon.STATE_DIR), 0o700)

    def test_error_log_is_owner_only(self):
        self.beacon.log_error("cli.render", "something failed")
        self.assertEqual(self._mode(self.beacon.LOGS_DIR), 0o700)
        self.assertEqual(self._mode(self.beacon.ERRORS_LOG), 0o600)

    def test_error_log_created_by_initialization_is_owner_only(self):
        # ensure_initialized creates the log empty so `doctor` can name a path
        # that exists — and it, not log_error, is what usually creates the file,
        # so an `open` mode in log_error alone never fires.
        os.umask(0o022)
        self.beacon.ensure_initialized()
        self.assertEqual(self._mode(self.beacon.ERRORS_LOG), 0o600)
        self.beacon.log_error("cli.render", "something failed")
        self.assertEqual(self._mode(self.beacon.ERRORS_LOG), 0o600)

    def test_a_log_left_world_readable_by_an_earlier_version_converges(self):
        self.beacon.log_error("cli.render", "first")
        os.chmod(self.beacon.ERRORS_LOG, 0o644)
        self.beacon.log_error("cli.render", "second")
        self.assertEqual(self._mode(self.beacon.ERRORS_LOG), 0o600)

    def test_initialization_creates_every_dir_owner_only(self):
        self.beacon.ensure_initialized()
        for d in (self.beacon.DATA_DIR, self.beacon.STATE_DIR,
                  self.beacon.CACHE_DIR, self.beacon.LOGS_DIR):
            self.assertEqual(self._mode(d), 0o700, d)

    def test_pane_cache_is_owner_only(self):
        # The per-pane handoff carries the session's cwd, and the shell probes
        # the engagement marker by existence — both need only the owner.
        with mock.patch.object(self.beacon, "_iterm_cache_key", return_value="GUID-1"):
            self.beacon.place_engagement_marker()
        self.assertEqual(self._mode(self.beacon.CACHE_DIR), 0o700)
        self.assertEqual(self._mode(self.beacon.CACHE_DIR / "engaged-GUID-1"), 0o600)

    def test_export_dump_is_owner_only(self):
        # A dump is every session's turn text in one file.
        self.beacon.write_state("latest_turn_full", "a private turn")
        dest = self.data_dir / "dump.json"
        self.beacon.cmd_export(self.beacon.argparse.Namespace(
            out_file=str(dest), compress=False))
        self.assertEqual(self._mode(dest), 0o600)

    def test_compressed_dump_is_owner_only_and_complete(self):
        # The gzip path writes through a raw fd, and a GzipFile does not close a
        # fileobj it was handed — so the round-trip is what proves the buffer
        # reached disk.
        self.beacon.write_state("latest_turn_full", "a private turn")
        dest = self.data_dir / "dump.json.gz"
        self.beacon.cmd_export(self.beacon.argparse.Namespace(
            out_file=str(dest), compress=True))
        self.assertEqual(self._mode(dest), 0o600)
        payload = json.loads(gzip.decompress(dest.read_bytes()))
        self.assertEqual(
            [rec["fields"]["latest_turn_full"] for rec in payload["sessions"]],
            ["a private turn"])


class CompressedExportToStdout(BeaconTest):
    """DUMP-02: `--compress` gzips the dump wherever it goes, stdout included."""

    def test_stdout_gets_gzip(self):
        self.beacon.write_state("latest_turn_full", "a private turn")
        raw = io.BytesIO()
        out = types.SimpleNamespace(buffer=raw, write=lambda _: None)
        with mock.patch.object(self.beacon.sys, "stdout", out):
            self.beacon.cmd_export(self.beacon.argparse.Namespace(
                out_file=None, compress=True))
        payload = json.loads(gzip.decompress(raw.getvalue()))
        self.assertEqual(
            [rec["fields"]["latest_turn_full"] for rec in payload["sessions"]],
            ["a private turn"])


class BinaryWritesSurviveTheOpener(BeaconTest):
    """`_open_private` hands `os.fdopen` a raw descriptor, and on Windows a raw
    descriptor defaults to the CRT's text mode — which would translate newlines
    below the text layer that already translates them. These run everywhere:
    the platform that can break them is the one that skips
    `StateFilePermissions`, so nothing else would catch it."""

    def test_binary_bytes_round_trip_unmodified(self):
        raw = b"\r\n\x00\x1f gzip-ish \n\r payload \x8b"
        path = self.data_dir / "blob.bin"
        with self.beacon._open_private(path, "wb") as fh:
            fh.write(raw)
        self.assertEqual(path.read_bytes(), raw)

    def test_a_compressed_dump_round_trips(self):
        # The one production caller that writes binary through the opener.
        self.beacon.write_state("latest_turn_full", "line one\nline two")
        dest = self.data_dir / "dump.json.gz"
        self.beacon.cmd_export(self.beacon.argparse.Namespace(
            out_file=str(dest), compress=True))
        payload = json.loads(gzip.decompress(dest.read_bytes()))
        self.assertEqual(
            [r["fields"]["latest_turn_full"] for r in payload["sessions"]],
            ["line one\nline two"])

    def test_text_writes_read_back_as_written(self):
        self.beacon.write_state("task", "ship it")
        self.assertEqual(self.beacon.read_state("task"), "ship it")

    def test_appends_accumulate_one_record_per_line(self):
        for i in range(3):
            self.beacon.log_error("cli.render", f"failure {i}")
        self.assertEqual([r["detail"] for r in self.beacon.read_error_log()],
                         ["failure 0", "failure 1", "failure 2"])


class AutomaticStateSweep(BeaconTest):
    """WIP-06: the age sweep runs on the session's behalf at SessionStart.
    Reachable only as a CLI verb it went unrun, and state accumulated for every
    pane ever opened — turn text included — with nothing collecting it."""

    OLD = 1_600_000_000.0

    def _stale_session(self, sh="deadbeefdead"):
        sd = self.beacon.STATE_DIR
        self.beacon._mkdir_private(sd)
        p = sd / f"{sh}.latest_turn_full"
        self.beacon._write_private(p, "an old turn")
        os.utime(p, (self.OLD, self.OLD))
        return p

    def test_sweep_removes_state_idle_past_the_retention_window(self):
        p = self._stale_session()
        self.beacon._sweep_stale_state()
        self.assertFalse(p.exists())

    def test_sweep_keeps_recent_state(self):
        self.beacon.write_state("latest_turn_full", "a live turn")
        self.beacon._sweep_stale_state()
        self.assertEqual(self.beacon.read_state("latest_turn_full"), "a live turn")

    def test_sweep_is_throttled_by_its_stamp(self):
        self.beacon._sweep_stale_state()
        stamp = self.beacon.CACHE_DIR / self.beacon.PRUNE_STAMP
        self.assertTrue(stamp.exists())
        p = self._stale_session()
        self.beacon._sweep_stale_state()
        self.assertTrue(p.exists(), "a second sweep the same day should not scan")

    def test_sweep_runs_again_once_the_stamp_ages_out(self):
        self.beacon._sweep_stale_state()
        stamp = self.beacon.CACHE_DIR / self.beacon.PRUNE_STAMP
        aged = time.time() - self.beacon.PRUNE_INTERVAL_SECONDS - 1
        os.utime(stamp, (aged, aged))
        p = self._stale_session()
        self.beacon._sweep_stale_state()
        self.assertFalse(p.exists())

    def test_the_stamp_survives_the_cache_sweep(self):
        # _prune_cache enumerates the per-pane filename shapes; the stamp is not
        # one of them, and collecting it would make the throttle a no-op.
        self.beacon._sweep_stale_state()
        stamp = self.beacon.CACHE_DIR / self.beacon.PRUNE_STAMP
        os.utime(stamp, (self.OLD, self.OLD))
        self.beacon._prune_cache(time.time())
        self.assertTrue(stamp.exists())

    def test_sweep_cost_does_not_grow_with_session_count(self):
        """The sweep runs on a hook (NFR-01), so its directory reads must be a
        fixed number of whole-dir passes — not one glob per session, which is
        what `cmd_prune` did when it was only ever a CLI verb."""
        def scans_for(n):
            self.beacon._mkdir_private(self.beacon.STATE_DIR)
            for i in range(n):
                sh = f"{i:016x}"
                for field in ("anchor.project", "latest_turn_full"):
                    q = self.beacon.STATE_DIR / f"{sh}.{field}"
                    self.beacon._write_private(q, "old")
                    os.utime(q, (self.OLD, self.OLD))
            calls = []
            real = os.scandir
            with mock.patch.object(os, "scandir",
                                   side_effect=lambda p=".": calls.append(p) or real(p)):
                self.beacon._prune_state(time.time())
            return len(calls)

        few = scans_for(4)
        many = scans_for(60)
        self.assertEqual(few, many, "scan count must not scale with sessions")

    def test_a_failing_sweep_is_logged_not_raised(self):
        with mock.patch.object(self.beacon, "_prune_state",
                               side_effect=RuntimeError("disk gone")):
            self.beacon._sweep_stale_state()
        self.assertEqual([r["op"] for r in self.beacon.read_error_log()], ["prune.auto"])


class ExportImport(BeaconTest):
    """DUMP-01..DUMP-03: lossless backup/restore of the state-file directory."""

    def _seed(self):
        sd = self.beacon.STATE_DIR
        sd.mkdir(parents=True, exist_ok=True)
        h1, h2 = "aaaa11112222", "bbbb33334444"
        (sd / f"{h1}.anchor.project").write_text("widget")
        (sd / f"{h1}.claude_session_id").write_text("sid-one\n")
        # Non-ASCII on purpose: catches any read/write that skips encoding="utf-8"
        # (cp1252 on Windows would corrupt these glyphs and break the round-trip).
        (sd / f"{h1}.latest_turn").write_text(json.dumps(
            {"role": "agent", "text": "⇄ pushed 🚀", "at": "2026-07-07T00:00:00+00:00"}))
        (sd / f"{h1}.pending-attention").write_text("")  # empty marker must survive
        (sd / f"{h2}.anchor.project").write_text("gadget")
        old = 1_600_000_000.0
        for p in sd.glob(f"{h1}.*"):
            os.utime(p, (old, old))
        return h1, h2, old

    def _args(self, **kw):
        return self.beacon.argparse.Namespace(**kw)

    def test_export_envelope_surfaces_join_key_and_raw_fields(self):
        h1, h2, _ = self._seed()
        out = Path(self._tmp.name) / "dump.json"
        self.beacon.cmd_export(self._args(out_file=str(out), compress=False))
        d = json.loads(out.read_text())
        self.assertEqual(d["schemaVersion"], 1)
        self.assertTrue(d["generator"].startswith("beacon "))
        byhash = {s["hash"]: s for s in d["sessions"]}
        self.assertIn(h1, byhash)
        self.assertIn(h2, byhash)
        # claude_session_id is surfaced per record — the tack-export join key.
        self.assertEqual(byhash[h1]["claude_session_id"], "sid-one")
        # Raw field text is preserved verbatim, including the empty attention marker.
        self.assertEqual(byhash[h1]["fields"]["pending-attention"], "")
        self.assertEqual(byhash[h1]["fields"]["anchor.project"], "widget")

    def test_roundtrip_restores_bytes_and_mtime(self):
        h1, h2, old = self._seed()
        sd = self.beacon.STATE_DIR
        before = {p.name: p.read_text() for p in sd.glob(f"{h1}.*")}
        out = Path(self._tmp.name) / "dump.json.gz"  # .gz suffix triggers gzip
        self.beacon.cmd_export(self._args(out_file=str(out), compress=False))
        for p in list(sd.glob(f"{h1}.*")) + list(sd.glob(f"{h2}.*")):
            p.unlink()
        self.beacon.cmd_import(self._args(file=str(out), force=False))
        after = {p.name: p.read_text() for p in sd.glob(f"{h1}.*")}
        self.assertEqual(before, after)
        newest = max(os.stat(p).st_mtime for p in sd.glob(f"{h1}.*"))
        self.assertAlmostEqual(newest, old, delta=1)

    def test_import_is_nondestructive_until_force(self):
        h1, _, _ = self._seed()
        sd = self.beacon.STATE_DIR
        out = Path(self._tmp.name) / "dump.json"
        self.beacon.cmd_export(self._args(out_file=str(out), compress=False))
        (sd / f"{h1}.anchor.project").write_text("MUTATED")
        self.beacon.cmd_import(self._args(file=str(out), force=False))
        self.assertEqual((sd / f"{h1}.anchor.project").read_text(), "MUTATED")
        self.beacon.cmd_import(self._args(file=str(out), force=True))
        self.assertEqual((sd / f"{h1}.anchor.project").read_text(), "widget")

    def test_import_refuses_unknown_schema_version(self):
        out = Path(self._tmp.name) / "bad.json"
        out.write_text(json.dumps({"schemaVersion": 999, "sessions": []}))
        with self.assertRaises(SystemExit):
            self.beacon.cmd_import(self._args(file=str(out), force=False))

    def test_import_rejects_path_traversal_field(self):
        sd = self.beacon.STATE_DIR
        sd.mkdir(parents=True, exist_ok=True)
        out = Path(self._tmp.name) / "evil.json"
        out.write_text(json.dumps({"schemaVersion": 1, "sessions": [
            {"hash": "deadbeef1234", "mtime": None, "fields": {"../../pwned": "x"}},
        ]}))
        self.beacon.cmd_import(self._args(file=str(out), force=False))
        self.assertFalse((Path(self._tmp.name) / "pwned").exists())
        self.assertEqual(list(sd.glob("deadbeef1234.*")), [])


class CompletionsMatchSubcommands(BeaconTest):
    """CI guard: the zsh completion command list must cover every subcommand the
    argparse parser accepts, minus the intentionally-hidden internal ones. Fails
    on drift in either direction — a new command that skipped ZSH_COMPLETION, or
    a completion entry for a command that no longer exists."""

    def test_no_completion_drift(self):
        b = self.beacon
        sub = next(a for a in b._build_parser()._actions
                   if isinstance(a, b.argparse._SubParsersAction))
        parser_cmds = set(sub.choices)

        # Anchor on the array's closing `)` — alone on its own line — so a
        # literal `)` inside a description (e.g. "(project|task|status)") can't
        # truncate the block.
        block = b.re.search(r"commands=\((.*?)^\s*\)",
                            b.ZSH_COMPLETION, b.re.S | b.re.M).group(1)
        completion_cmds = set(b.re.findall(r"'([a-z][a-z-]*):", block))

        expected = parser_cmds - b._UNCOMPLETED_COMMANDS
        self.assertEqual(
            completion_cmds, expected,
            f"completion drift — missing from ZSH_COMPLETION: "
            f"{sorted(expected - completion_cmds)}; "
            f"stale (no such subcommand): {sorted(completion_cmds - expected)}",
        )

    def test_hidden_commands_are_real_subcommands(self):
        b = self.beacon
        sub = next(a for a in b._build_parser()._actions
                   if isinstance(a, b.argparse._SubParsersAction))
        self.assertLessEqual(b._UNCOMPLETED_COMMANDS, set(sub.choices))

    def test_no_flag_drift(self):
        """The subcommand list was guarded and the flags were not, so `--timing`,
        `--clear-screen`, and `--print` all shipped uncompletable while the
        edit-time hook was already nudging about "any subcommand or flag"."""
        b = self.beacon
        sub = next(a for a in b._build_parser()._actions
                   if isinstance(a, b.argparse._SubParsersAction))
        # Walked line by line rather than matched: arms nest their own `case`
        # (so a non-greedy `esac` stops inside one), and a short arm closes with
        # `;;` on its own line rather than below it.
        completed: dict[str, set] = {}
        current: list[str] = []
        for line in b.ZSH_COMPLETION.splitlines():
            header = b.re.match(r"^ {4}([a-z][a-z|-]*)\)", line)
            if header:
                current = header.group(1).split("|")
                for name in current:
                    completed.setdefault(name, set())
            elif b.re.match(r"^ {0,2}\S", line):
                current = []          # left the outer case body
            for flag in b.re.findall(r"(--[a-z][a-z-]*)", line):
                for name in current:
                    completed[name].add(flag)

        for name, parser in sub.choices.items():
            if name in b._UNCOMPLETED_COMMANDS:
                continue
            real = {o for a in parser._actions for o in a.option_strings
                    if o.startswith("--") and o != "--help"}
            with self.subTest(cmd=name):
                self.assertEqual(
                    completed.get(name, set()), real,
                    f"`{name}` completion flags drifted — missing: "
                    f"{sorted(real - completed.get(name, set()))}; "
                    f"stale: {sorted(completed.get(name, set()) - real)}",
                )


class DocsCiteRealPaths(unittest.TestCase):
    """Every repo-relative path a doc names in backticks must exist.

    Three tables went on citing `skills/` for releases after the directory was
    deleted and SPEC.md had recorded the plugin ships no skill — the kind of
    claim a reader trusts and no test was watching."""

    DOCS = ("README.md", "AGENTS.md", "docs/README.md", "docs/iterm/layout.md",
            "docs/statusline.md", "docs/palette.md", "docs/why.md", "docs/demo.md")

    # A backticked repo-relative path: it must carry a slash, which is what
    # separates `hooks/` and `iterm/make-bg.py` from a bare `config.json` that
    # names a file in the user's home.
    PATH_RE = re.compile(r"`([A-Za-z0-9_.][A-Za-z0-9_.-]*/[A-Za-z0-9_./-]*)`")

    # Directories belonging to iTerm2, Claude Code, or other projects' layouts.
    EXTERNAL_ROOTS = {"DynamicProfiles", "public", "static", "Application Support"}

    # Rendered by `shipyard build-docs` from SPEC.md, the rules, the CLI
    # manifest, and the plugin icon, and gitignored — so they exist after a docs
    # build and never in a fresh checkout.
    GENERATED = {"docs/spec.md", "docs/rules/", "docs/skills/", "docs/guides/",
                 "docs/cli.md", "docs/favicon.svg"}

    def test_every_cited_path_exists(self):
        missing = []
        for rel in self.DOCS:
            doc = REPO_ROOT / rel
            if not doc.exists():
                missing.append(f"{rel} (the doc itself)")
                continue
            body = doc.read_text(encoding="utf-8")
            for m in self.PATH_RE.finditer(body):
                cited = m.group(1)
                root = cited.split("/")[0]
                # A slash alone doesn't make a path: `origin/HEAD` is a git ref,
                # `chris-peterson/gitconfig` a repo slug, `StandardOut/ErrorPath`
                # a pair of plist keys. What marks a citation of *this* repo is a
                # trailing slash (a directory, which is the form that went stale)
                # or a first segment that is really a top-level entry.
                claims_repo = cited.endswith("/") or (REPO_ROOT / root).exists()
                if (not claims_repo
                        or cited.startswith(("~", "/", "http", "."))
                        or root in self.EXTERNAL_ROOTS
                        or any(cited.startswith(g) for g in self.GENERATED)):
                    continue
                if not (REPO_ROOT / cited).exists():
                    line = body[:m.start()].count("\n") + 1
                    missing.append(f"{rel}:{line} cites `{cited}`")
        self.assertEqual(missing, [], "docs cite paths that don't exist: " + "; ".join(missing))


class PaletteHexesRestatedElsewhere(unittest.TestCase):
    """COLOR_PALETTE is the source of the three activity hues, and two files
    restate them because neither can read python: the dashboard's CSS custom
    properties, whose card dot has to match the same session's tab, and the
    palette doc, which shows the hue it names. Both say not to drift them —
    this is what checks it."""

    def setUp(self):
        self.beacon = _load_beacon(REPO_ROOT / "tests")

    # Both assert on a match rather than on the haystack, so a drift failure
    # names the hue that moved instead of printing the file it looked in.

    def test_the_dashboard_css_var_carries_each_hue(self):
        html = (REPO_ROOT / "dashboard" / "index.html").read_text(encoding="utf-8")
        for state, hex6 in self.beacon.COLOR_PALETTE.items():
            with self.subTest(state=state):
                self.assertTrue(
                    re.search(rf"--{state}:\s*#{hex6}\b", html),
                    f"dashboard/index.html: --{state} is not #{hex6}")

    def test_the_spec_color_table_matches_the_status_panel(self):
        """THEME-03 calls its hexes authoritative, so the hooks module that draws
        them is compared to the table rather than trusted to agree."""
        documented = dict(re.findall(
            r"\| `((?:WEB|CODE)_HUE|BRANCH_HUE\.\w+)`\s*\| `(#[0-9a-f]{6})`",
            (REPO_ROOT / "SPEC.md").read_text(encoding="utf-8")))
        module = (REPO_ROOT / "hooks" / "status-panel.tsx").read_text(encoding="utf-8")
        drawn = dict(re.findall(r"const ((?:WEB|CODE)_HUE) = '(#[0-9a-f]{6})'", module))
        branch = re.search(r"const BRANCH_HUE[^{]*\{([^}]*)\}", module).group(1)
        drawn.update({f"BRANCH_HUE.{k}": v for k, v in re.findall(r"(\w+): '(#[0-9a-f]{6})'", branch)})
        self.assertEqual(len(documented), 6, documented)
        self.assertEqual(documented, drawn)

    @unittest.skipUnless(shutil.which("node"), "node is not installed")
    def test_the_dashboard_script_parses(self):
        """One syntax error stops the whole dashboard, and the page has no build
        step to catch it: a CSS escape like `\\00a0` inside the pop-out's
        template-literal stylesheet is an octal escape JavaScript refuses."""
        html = (REPO_ROOT / "dashboard" / "index.html").read_text(encoding="utf-8")
        scripts = re.findall(r"<script(?![^>]*\bsrc=)[^>]*>(.*?)</script>", html, re.S)
        self.assertTrue(scripts)
        for i, script in enumerate(scripts):
            with tempfile.NamedTemporaryFile("w", suffix=".js", delete=False, encoding="utf-8") as f:
                f.write(script)
            self.addCleanup(os.unlink, f.name)
            r = subprocess.run(["node", "--check", f.name], capture_output=True, text=True)
            self.assertEqual(r.returncode, 0, f"inline script {i}: {r.stderr}")

    def test_the_dashboard_cards_take_the_ribbon_hue(self):
        """WIP-17: a moded card echoes the status panel's ribbon, so its tint is
        the mode's `band`, and a mode with no ribbon leaves its card plain."""
        html = (REPO_ROOT / "dashboard" / "index.html").read_text(encoding="utf-8")
        drawn = dict(re.findall(r"\.card\.mode-(\w+)\s*\{\s*--mode-band:\s*(#[0-9a-f]{6});", html))
        bands = {m: spec["band"] for m, spec in self.beacon.MODE_SPECS.items() if spec.get("band")}
        self.assertEqual(drawn, bands)

    def test_the_mode_ribbon_meets_wcag_aa(self):
        """A mode's ribbon in the status panel is text on its `band` hue, so both
        of the panel's ribbon foregrounds must clear WCAG 2.x AA for body text
        (4.5:1) on every band. Read from the hooks module so the two can't drift."""
        module = (REPO_ROOT / "hooks" / "status-panel.tsx").read_text(encoding="utf-8")
        fgs = dict(re.findall(r"const (RIBBON_(?:TEXT|HINT)) = '(#[0-9a-f]{6})'", module))
        self.assertEqual(set(fgs), {"RIBBON_TEXT", "RIBBON_HINT"})

        def luminance(hexstr):
            channels = [int(hexstr.lstrip("#")[i:i + 2], 16) / 255 for i in (0, 2, 4)]
            r, g, b = (c / 12.92 if c <= 0.04045 else ((c + 0.055) / 1.055) ** 2.4
                       for c in channels)
            return 0.2126 * r + 0.7152 * g + 0.0722 * b

        bands = {m: spec["band"] for m, spec in self.beacon.MODE_SPECS.items() if spec.get("band")}
        # The sweep's inactive look draws its own ribbon, so it clears the same bar.
        bands.update({f"{m}.inactive": spec["inactive"]["band"]
                      for m, spec in self.beacon.MODE_SPECS.items() if spec.get("inactive")})
        # A held review takes the slab in its own hue (STATUS-04), under the same text.
        bands["review"] = self.beacon.REVIEW_PANEL["band"]
        self.assertIn("pause", bands)
        self.assertIn("pause.inactive", bands)
        for mode, band in bands.items():
            for name, fg in fgs.items():
                with self.subTest(mode=mode, fg=name):
                    hi, lo = sorted((luminance(fg), luminance(band)), reverse=True)
                    ratio = (hi + 0.05) / (lo + 0.05)
                    self.assertGreaterEqual(ratio, 4.5, f"{name} {fg} on {mode} {band}: {ratio:.2f}:1")

    def test_the_palette_doc_shows_each_hue(self):
        doc = (REPO_ROOT / "docs" / "palette.md").read_text(encoding="utf-8")
        for state, hex6 in self.beacon.COLOR_PALETTE.items():
            with self.subTest(state=state):
                self.assertTrue(
                    f"#{hex6}" in doc,
                    f"docs/palette.md does not show #{hex6} for {state}")

def _load_beacon_iterm():
    path = REPO_ROOT / "bin" / "beacon-iterm"
    sys.modules.pop("beacon_iterm", None)
    loader = importlib.machinery.SourceFileLoader("beacon_iterm", str(path))
    spec = importlib.util.spec_from_loader("beacon_iterm", loader)
    module = importlib.util.module_from_spec(spec)
    loader.exec_module(module)
    return module


class ConfigureLayoutAudit(unittest.TestCase):
    """`beacon-iterm configure` audits app-wide iTerm2 layout prefs read-only:
    reports drift, exits non-zero on it, and issues no `defaults write`."""

    def setUp(self):
        self.iterm = _load_beacon_iterm()

    def _run(self, values, record=None):
        def fake_run(cmd, *a, **k):
            if record is not None:
                record.append(cmd)
            if list(cmd[:2]) == ["defaults", "export"]:
                # A keymap row reads the domain as XML (`_read_key_binding`).
                keymap = {}
                if (values.get("GlobalKeyMap") or "").startswith("send ESC "):
                    keymap[self.iterm.RETIRED_PICK_KEY_ENTRY] = {
                        "Action": 10, "Text": values["GlobalKeyMap"].removeprefix("send ESC ")}
                # The shell-title row reads the default profile from it.
                saved = [{"Name": "Default", "Guid": "USER-DEFAULT"}]
                return subprocess.CompletedProcess(cmd, 0, stdout=plistlib.dumps(
                    {"GlobalKeyMap": keymap, "New Bookmarks": saved}), stderr=b"")
            key = cmd[-1]
            if key in values:
                return subprocess.CompletedProcess(cmd, 0, stdout=values[key] + "\n", stderr="")
            return subprocess.CompletedProcess(cmd, 1, stdout="", stderr="does not exist")
        buf = io.StringIO()
        with mock.patch("subprocess.run", side_effect=fake_run), \
                contextlib.redirect_stdout(buf), \
                self.assertRaises(SystemExit) as cm:
            self.iterm.cmd_configure(types.SimpleNamespace(write=False, yes=False, keys=None, tab_style="minimal", tab_font_size=16, tab_vertical_padding=0, pane_title_bar="off", rich_tabs="off"))
        return cm.exception.code, buf.getvalue()

    def _aligned(self):
        return {**{s["key"]: s["want"] for s in self.iterm.RECOMMENDED_LAYOUT},
                "Default Bookmark Guid": "USER-DEFAULT"}

    def test_all_aligned_exits_zero(self):
        code, out = self._run(self._aligned())
        self.assertEqual(code, 0)
        self.assertIn("All aligned", out)

    def test_drift_exits_nonzero_and_names_setting(self):
        vals = self._aligned()
        del vals["HTMLTabTitles"]
        code, out = self._run(vals)
        self.assertEqual(code, 1)
        self.assertIn("HTMLTabTitles", out)
        self.assertIn("1 of", out)

    def test_the_retired_cmd_k_binding_reads_as_drift(self):
        """3.0.0 bound ⌘K to the picker 3.0.1 removed; where that binding is
        still in place the audit flags it, and an unbound ⌘K is aligned."""
        drifted = self._aligned()
        drifted["GlobalKeyMap"] = self.iterm.RETIRED_PICK_KEY_BINDING
        code, out = self._run(drifted)
        self.assertEqual(code, 1)
        self.assertIn("GlobalKeyMap", out)
        code, _ = self._run(self._aligned())
        self.assertEqual(code, 0)

    def test_a_cmd_k_the_user_bound_is_theirs(self):
        row = next(s for s in self.iterm.RECOMMENDED_LAYOUT if s["type"] == "keymap")
        self.assertTrue(self.iterm._aligned(row, "send ESC [99;9u"))
        self.assertTrue(self.iterm._aligned(row, "action 12"))
        self.assertFalse(self.iterm._aligned(row, self.iterm.RETIRED_PICK_KEY_BINDING))

    def test_removing_cmd_k_writes_back_the_users_other_bindings(self):
        """`defaults` can't remove one dictionary entry, so the dictionary is
        written back whole, less beacon's."""
        row = next(s for s in self.iterm.RECOMMENDED_LAYOUT if s["type"] == "keymap")
        keymap = {"0xf729-0x100000": {"Action": 5, "Text": ""},
                  row["entry"]: {"Action": 10, "Text": "[107;9u"}}
        args = self.iterm._defaults_write_args(row, keymap)
        self.assertEqual(len(args), 1)
        self.assertIn("<key>0xf729-0x100000</key>", args[0])
        self.assertNotIn(row["entry"], args[0])

    def test_a_forced_write_leaves_a_key_map_without_the_binding_alone(self):
        """`--keys` skips the drift check, so the write itself declines a key map
        holding no beacon ⌘K: writing it back would replace iTerm2's stock
        bindings, or a ⌘K of the user's own."""
        row = next(s for s in self.iterm.RECOMMENDED_LAYOUT if s["type"] == "keymap")
        calls = []

        def fake_run(cmd, *a, **k):
            calls.append(cmd)
            return subprocess.CompletedProcess(cmd, 0, stdout=plistlib.dumps({"HideTab": False}), stderr=b"")
        with mock.patch("subprocess.run", side_effect=fake_run), \
                contextlib.redirect_stdout(io.StringIO()):
            self.iterm._apply_layout([row], relaunch=False)
        self.assertFalse([c for c in calls if c[:2] == ["defaults", "write"]])

    def _hand_back(self, restore="A6D6E8B9-0000-4000-8000-000000000001"):
        with mock.patch.object(self.iterm, "_beacon_profile_parent", return_value=restore):
            return self.iterm._recommended_layout("minimal")[0]

    def test_rich_off_hands_the_default_profile_back(self):
        # CLI-18d: rich tabs make beacon the default; off, a pane opened on it
        # refuses the shell's title (TITLE-03), so the default goes back.
        row = self._hand_back()
        self.assertEqual(row["key"], "Default Bookmark Guid")
        self.assertFalse(self.iterm._aligned(row, self.iterm.BEACON_PROFILE_GUID))
        self.assertTrue(self.iterm._aligned(row, "SOME-OTHER-GUID"))
        with mock.patch.object(self.iterm, "_beacon_profile_parent", return_value="X"):
            self.assertNotIn("Default Bookmark Guid",
                             [s["key"] for s in self.iterm._recommended_layout("minimal", rich=True)[1:]])

    def _write(self, row, current):
        calls = []

        def fake_run(cmd, *a, **k):
            calls.append(cmd)
            return subprocess.CompletedProcess(cmd, 0, stdout=f"{current}\n", stderr="")
        with mock.patch("subprocess.run", side_effect=fake_run), \
                contextlib.redirect_stdout(io.StringIO()):
            self.iterm._apply_layout([row], relaunch=False)
        return [c for c in calls if c[:2] in (["defaults", "write"], ["defaults", "delete"])]

    def test_the_hand_back_writes_the_profile_beacon_inherits_from(self):
        restore = "A6D6E8B9-0000-4000-8000-000000000001"
        writes = self._write(self._hand_back(restore), self.iterm.BEACON_PROFILE_GUID)
        self.assertEqual(writes, [["defaults", "write", "com.googlecode.iterm2",
                                   "Default Bookmark Guid", "-string", restore]])

    def test_the_hand_back_never_leaves_iterm_without_a_default(self):
        # A delete would let iTerm2 pick a default of its own.
        self.assertEqual(self._write(self._hand_back(None), self.iterm.BEACON_PROFILE_GUID), [])

    def test_the_hand_back_leaves_a_default_the_user_chose(self):
        self.assertEqual(self._write(self._hand_back(), "SOME-OTHER-GUID"), [])

    def test_the_parent_is_found_by_name_when_no_guid_is_pinned(self):
        # Before rich tabs pinned it, the profile named its parent `Default`.
        home = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, home)
        dyn = home / "Library" / "Application Support" / "iTerm2" / "DynamicProfiles"
        dyn.mkdir(parents=True)
        (dyn / "beacon.json").write_text(json.dumps({"Profiles": [
            {"Guid": self.iterm.BEACON_PROFILE_GUID, "Dynamic Profile Parent Name": "Default"}]}))
        saved = plistlib.dumps({"New Bookmarks": [
            {"Name": "Default", "Guid": "USER-DEFAULT"},
            {"Name": "beacon", "Guid": self.iterm.BEACON_PROFILE_GUID}]})
        with mock.patch.object(Path, "home", return_value=home), \
                mock.patch("subprocess.run", return_value=subprocess.CompletedProcess([], 0, stdout=saved)):
            self.assertEqual(self.iterm._beacon_profile_parent(), "USER-DEFAULT")

    def _shell_title(self, profiles, default="USER-DEFAULT", parent=None):
        """Run the shell-title row's read and write against a fake domain."""
        row = self.iterm._SHELL_TITLE
        domain = {"Default Bookmark Guid": default, "New Bookmarks": profiles}
        calls = []

        def fake_run(cmd, *a, **k):
            calls.append(cmd)
            if cmd[:2] == ["defaults", "export"]:
                return subprocess.CompletedProcess(cmd, 0, stdout=plistlib.dumps(domain), stderr=b"")
            if cmd[:2] == ["defaults", "read"]:
                return subprocess.CompletedProcess(cmd, 0, stdout=f"{domain.get(cmd[3])}\n", stderr="")
            return subprocess.CompletedProcess(cmd, 0, stdout="", stderr="")
        with mock.patch("subprocess.run", side_effect=fake_run), \
                mock.patch.object(self.iterm, "_beacon_profile_parent", return_value=parent), \
                contextlib.redirect_stdout(io.StringIO()):
            current = self.iterm._current(row)
            self.iterm._apply_layout([row], relaunch=False)
        writes = [c for c in calls if c[:2] == ["defaults", "write"]]
        return current, writes

    def test_both_layouts_let_a_shell_title_its_tab(self):
        # §6.5: a plain shell's title is OSC 0, dropped on a profile that
        # refuses terminal-set titles; rich line 1 falls back to the same title.
        for rich in (False, True):
            with self.subTest(rich=rich), \
                    mock.patch.object(self.iterm, "_beacon_profile_parent", return_value=None):
                keys = [s["key"] for s in self.iterm._recommended_layout("minimal", rich=rich)]
                self.assertIn("Allow Title Setting", keys)

    def test_a_profile_that_refuses_titles_is_drift_and_the_write_allows_them(self):
        other = {"Name": "Work", "Guid": "OTHER", "Allow Title Setting": False,
                 "Normal Font": "Menlo 12", "Ansi 0 Color": {"Red Component": 0.123456789}}
        mine = {"Name": "Default", "Guid": "USER-DEFAULT", "Allow Title Setting": False,
                "Title Components": 1}
        current, writes = self._shell_title([mine, other])
        self.assertEqual(current, "0")
        self.assertEqual(len(writes), 1)
        self.assertEqual(writes[0][:4], ["defaults", "write", "com.googlecode.iterm2", "New Bookmarks"])
        written = plistlib.loads(('<?xml version="1.0" encoding="UTF-8"?><plist version="1.0">'
                                  + writes[0][4] + "</plist>").encode())
        self.assertEqual(written[0], {**mine, "Allow Title Setting": True})
        self.assertEqual(written[1], other, "every other profile goes back as it was read")

    def test_unset_is_itermss_own_default_which_allows_titles(self):
        current, writes = self._shell_title([{"Name": "Default", "Guid": "USER-DEFAULT"}])
        self.assertEqual(current, "1")
        self.assertEqual(writes, [])

    def test_while_beacon_is_the_default_the_parent_is_the_shell_profile(self):
        # beacon refuses titles on purpose (TITLE-03); with rich tabs it is the
        # default and inherits the setting from its parent.
        parent = {"Name": "Default", "Guid": "PARENT", "Allow Title Setting": False}
        beacon = {"Name": "beacon", "Guid": self.iterm.BEACON_PROFILE_GUID, "Allow Title Setting": False}
        current, writes = self._shell_title([beacon, parent], default=self.iterm.BEACON_PROFILE_GUID,
                                            parent="PARENT")
        self.assertEqual(current, "0")
        written = plistlib.loads(('<?xml version="1.0" encoding="UTF-8"?><plist version="1.0">'
                                  + writes[0][4] + "</plist>").encode())
        self.assertEqual(written[0], beacon)
        self.assertTrue(written[1]["Allow Title Setting"])

    def test_a_default_that_is_no_saved_profile_is_left_alone(self):
        current, writes = self._shell_title([{"Name": "Other", "Guid": "OTHER"}])
        self.assertIsNone(current)
        self.assertEqual(writes, [])

    def test_tab_bar_stays_visible_at_one_tab(self):
        # A single-pane window is where most sessions live, and iTerm2 hides the
        # tab bar there by default — taking the tab color and two-line label with
        # it, which is the whole per-pane signal.
        spec = self._spec("HideTab")
        self.assertEqual(spec["want"], "0")
        self.assertEqual(spec["type"], "bool")
        self.assertEqual(self.iterm._defaults_write_args(spec), ["-bool", "false"])

    def test_minimal_side_strip_gets_its_own_tab_height(self):
        # iTerm2 3.7.0 reads CompactMinimalTabBarHeight, not DefaultTabBarHeight,
        # for the per-tab height of a Minimal left/right strip — which is the
        # layout every other row here recommends. Both are audited because which
        # one iTerm2 reads depends on its version; they agree so the strip is the
        # same height either way.
        side = self._spec("CompactMinimalTabBarHeight")
        self.assertEqual(side["type"], "float")
        self.assertEqual(side["want"], self._spec("DefaultTabBarHeight")["want"])
        self.assertEqual(self.iterm._defaults_write_args(side), ["-float", "52"])

    def test_tab_height_follows_the_font_size(self):
        # CLI-18a: iTerm2 hangs line 2 below the tab's center, so the height a
        # two-line label needs grows with the size; a fixed height was tuned for
        # one size and is slack or clipped at every other.
        self.assertEqual(self.iterm._tab_height(16), 52)
        self.assertEqual(self.iterm._tab_height(22), 72)
        heights = [self.iterm._tab_height(n) for n in self.iterm.TAB_FONT_SIZES]
        self.assertEqual(heights, sorted(heights))
        # Below 28pt iTerm2 stops drawing line 2 at all (supportsMultiLineLabels).
        self.assertGreaterEqual(min(heights), 28)
        layout = {s["key"]: s for s in self.iterm._recommended_layout("minimal", 20)}
        self.assertEqual(layout["CustomTabBarFontSize"]["want"], "20")
        for key in ("DefaultTabBarHeight", "CompactMinimalTabBarHeight"):
            self.assertEqual(layout[key]["want"], str(self.iterm._tab_height(20)))
        compact = {s["key"]: s for s in self.iterm._recommended_layout("compact", 20)}
        self.assertEqual(compact["DefaultTabBarHeight"]["want"], str(self.iterm._tab_height(20)))
        with self.assertRaises(ValueError):
            self.iterm._recommended_layout("minimal", 40)

    def test_vertical_padding_grows_the_tab_and_not_the_text(self):
        # CLI-18b: padding goes above and below the label, so the tab gains
        # twice it while the font size stays where the user put it.
        self.assertEqual(self.iterm._tab_height(16, 0), self.iterm._tab_height(16))
        self.assertEqual(self.iterm._tab_height(12, 20), self.iterm._tab_height(12) + 40)
        layout = {s["key"]: s for s in self.iterm._recommended_layout("minimal", 12, 10)}
        self.assertEqual(layout["CustomTabBarFontSize"]["want"], "12")
        for key in ("DefaultTabBarHeight", "CompactMinimalTabBarHeight"):
            self.assertEqual(layout[key]["want"], str(self.iterm._tab_height(12) + 20))
        for bad in (-1, 21):
            with self.subTest(padding=bad), self.assertRaises(ValueError):
                self.iterm._recommended_layout("minimal", 16, bad)

    def test_pane_title_bar_turns_on_the_bar_for_every_pane_and_nothing_else(self):
        # CLI-18c: a pane's close button lives on its title bar, and iTerm2
        # drops the bar from a lone pane unless told otherwise.
        for style in self.iterm.TAB_STYLES:
            with self.subTest(style=style):
                off = {s["key"]: s["want"] for s in self.iterm._recommended_layout(style)}
                on = {s["key"]: s["want"]
                      for s in self.iterm._recommended_layout(style, pane_title_bar=True)}
                self.assertNotIn("ShowPaneTitlesEvenIfOnlyOnePane", off)
                changed = {k: v for k, v in on.items() if off.get(k) != v}
                self.assertEqual(changed, {"ShowPaneTitles": "1",
                                           "ShowPaneTitlesEvenIfOnlyOnePane": "1"})

    def test_pane_title_bar_reaches_the_restart_helper(self):
        args = types.SimpleNamespace(tab_style="minimal", tab_font_size=16,
                                     tab_vertical_padding=0, pane_title_bar="on", rich_tabs="off")
        self.assertEqual(self.iterm._layout_flags(args)[-4:], ["--pane-title-bar", "on", "--rich-tabs", "off"])
        self.assertIs(self.iterm._layout_options(args)[-2], True)
        with mock.patch.object(self.iterm, "cmd_configure") as configure:
            self.iterm.main(["configure", *self.iterm._layout_flags(args)])
        self.assertEqual(configure.call_args.args[0].pane_title_bar, "on")

    def test_compact_recommends_its_own_style_and_drops_the_minimal_height(self):
        # Compact's left strip takes DefaultTabBarHeight, so the Minimal-only
        # per-tab height would be drift the user can't see any effect from.
        layout = {s["key"]: s for s in self.iterm._recommended_layout("compact")}
        self.assertEqual(layout["TabStyleWithAutomaticOption"]["want"], "6")
        self.assertNotIn("CompactMinimalTabBarHeight", layout)
        for key in ("MinimalSelectedTabUnderlineProminence", "MinimalTabStyleOutlineStrength"):
            self.assertNotIn(key, layout, "read by Minimal only")
        # Compact's tab style reads the label alpha too, so a 0.3 beacon wrote
        # there is drift to take back.
        self.assertIn("ColoredUnselectedTabTextProminence", layout)
        self.assertEqual(self.iterm._recommended_layout("minimal")[2:], self.iterm.RECOMMENDED_LAYOUT)
        regular = {s["key"]: s for s in self.iterm._recommended_layout("regular")}
        self.assertEqual(regular["TabStyleWithAutomaticOption"]["want"], "4")
        self.assertNotIn("MinimalSelectedTabUnderlineProminence", regular)
        with self.assertRaises(ValueError):
            self.iterm._recommended_layout("tahoe")

    def test_the_selected_tab_is_marked_by_its_outline_and_label(self):
        # Every tab in a state shares its fill, so the selected one is found by
        # the outline and its white label.
        self.assertEqual(self._spec("MinimalTabStyleOutlineStrength")["want"], "0.8")

    def test_unselected_labels_are_left_at_iterms_default(self):
        # 3.0.x dimmed them to 0.3, which faded the tabs the user isn't on into
        # their fill. Only that value is drift; anything else is the user's.
        spec = self._spec("ColoredUnselectedTabTextProminence")
        self.assertFalse(self.iterm._aligned(spec, "0.3"))
        for current in (None, "0.5", "0.7"):
            self.assertTrue(self.iterm._aligned(spec, current))

    def test_a_retired_value_is_deleted_not_overwritten(self):
        spec = self._spec("ColoredUnselectedTabTextProminence")
        calls = []

        def fake_run(cmd, *a, **k):
            calls.append(cmd)
            return subprocess.CompletedProcess(cmd, 0, stdout="0.3\n", stderr="")
        with mock.patch("subprocess.run", side_effect=fake_run), \
                contextlib.redirect_stdout(io.StringIO()):
            self.iterm._apply_layout([spec], relaunch=False)
        self.assertIn(["defaults", "delete", "com.googlecode.iterm2",
                       "ColoredUnselectedTabTextProminence"], calls)
        self.assertFalse([c for c in calls if c[:2] == ["defaults", "write"]])

    def _spec(self, key):
        for s in self.iterm.RECOMMENDED_LAYOUT:
            if s["key"] == key:
                return s
        self.fail(f"{key} is not in RECOMMENDED_LAYOUT")

    def test_never_writes_a_pref(self):
        # The bare form reads: the prefs themselves, and iTerm2's running state
        # to say whether those reads are the effective values. Nothing else, and
        # nothing that mutates — that boundary is what keeps it clear of the
        # plist-cache trap (§6.6).
        record = []
        self._run(self._aligned(), record=record)
        self.assertTrue(record)
        allowed = (["defaults", "read"], ["defaults", "export"], ["osascript", "-e"])
        for cmd in record:
            self.assertIn(list(cmd[:2]), [list(a) for a in allowed],
                          f"configure must only read, never write: {cmd}")
            self.assertNotIn("quit", cmd[-1], f"the audit must not act on iTerm2: {cmd}")


class ConfigureLayoutDefer(unittest.TestCase):
    """CLI-22 — `configure --defer` converges the layout without closing
    anything: now if iTerm2 is closed, else at the user's next quit."""

    def setUp(self):
        self.iterm = _load_beacon_iterm()
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        pidfile = Path(self._tmp.name) / "deferred.pid"
        patcher = mock.patch.object(self.iterm, "_deferred_pidfile", return_value=pidfile)
        patcher.start()
        self.addCleanup(patcher.stop)
        self.pidfile = pidfile

    def _args(self):
        return types.SimpleNamespace(tab_style="minimal", tab_font_size=16, tab_vertical_padding=0, pane_title_bar="off", rich_tabs="off", defer=True, write=False)

    def _drift(self):
        return list(self.iterm.RECOMMENDED_LAYOUT)

    def _run(self, running):
        buf = io.StringIO()
        with mock.patch.object(self.iterm, "_layout_drift", return_value=self._drift()), \
                mock.patch.object(self.iterm, "_is_iterm_running", return_value=running), \
                mock.patch.object(self.iterm, "_apply_layout") as applied, \
                mock.patch("subprocess.Popen") as popen, \
                contextlib.redirect_stdout(buf):
            popen.return_value.pid = os.getpid()
            self.iterm.cmd_configure(self._args())
        return applied, popen, buf.getvalue()

    def test_the_strip_width_is_only_a_starting_value(self):
        # Dragging the strip is the one way a user sets this, so any width they
        # chose satisfies the recommendation and a converging write never resets it.
        spec = next(s for s in self.iterm.RECOMMENDED_LAYOUT if s["key"] == "LeftTabBarWidth")
        self.assertTrue(self.iterm._aligned(spec, "390"))
        self.assertFalse(self.iterm._aligned(spec, None))

    def test_with_iterm_closed_they_are_written_now_without_a_relaunch(self):
        applied, popen, _ = self._run(running=False)
        keys = {s["key"] for s in applied.call_args.args[0]}
        self.assertEqual(keys, {s["key"] for s in self.iterm.RECOMMENDED_LAYOUT})
        self.assertEqual(applied.call_args.kwargs, {"relaunch": False})
        popen.assert_not_called()

    def test_with_iterm_running_a_helper_is_queued(self):
        _, popen, out = self._run(running=True)
        argv = popen.call_args.args[0]
        self.assertIn("--after-quit", argv)
        keys = set(argv[argv.index("--keys") + 1].split(","))
        self.assertEqual(keys, {s["key"] for s in self.iterm.RECOMMENDED_LAYOUT})
        self.assertIn("apply the next time you quit iTerm2", out)
        self.assertIn("--write --yes --keys", out)

    @unittest.skipIf(os.name == "nt", "no liveness probe on Windows: signal 0 is CTRL_C_EVENT")
    def test_a_queued_helper_is_reused(self):
        self._run(running=True)
        _, popen_again, _ = self._run(running=True)
        popen_again.assert_not_called()

    def test_the_liveness_probe_never_signals_on_windows(self):
        with mock.patch.object(self.iterm.os, "name", "nt"), \
                mock.patch.object(self.iterm.os, "kill") as kill:
            self.assertFalse(self.iterm._pid_alive(os.getpid()))
        kill.assert_not_called()


class ConfigureLayoutWrite(unittest.TestCase):
    """`configure --write` applies the layout without the Preferences GUI: it
    writes typed defaults only while iTerm2 is down, and when iTerm2 is up it
    hands off to a detached helper + quit rather than writing in-process (a
    running-iTerm2 write is clobbered on quit)."""

    def setUp(self):
        self.iterm = _load_beacon_iterm()
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        patcher = mock.patch.object(self.iterm, "_deferred_pidfile",
                                    return_value=Path(self._tmp.name) / "deferred.pid")
        patcher.start()
        self.addCleanup(patcher.stop)

    def _args(self, **kw):
        return types.SimpleNamespace(**{"write": True, "yes": True, "keys": None, "tab_style": "minimal", "tab_font_size": 16, "tab_vertical_padding": 0, "pane_title_bar": "off", "rich_tabs": "off", **kw})

    @staticmethod
    def _fake_run(calls, running: bool):
        """Stand-in for `subprocess.run` answering the osascript running-check
        with `running`, and everything else successfully."""
        def run(cmd, *a, **k):
            calls.append(cmd)
            out = ""
            if cmd[:1] == ["osascript"] and "is running" in cmd[-1]:
                out = "true" if running else "false"
            return subprocess.CompletedProcess(cmd, 0, stdout=out, stderr="")
        return run

    @staticmethod
    def _quit_requested(calls) -> bool:
        return any(c[:1] == ["osascript"] and "quit" in c[-1] for c in calls)

    def test_running_check_reads_iterm_not_the_process_table(self):
        """`pgrep -x iTerm2` never matches the running app — macOS matches `-x`
        against the full executable path — and the false negative sends the
        write into a live iTerm2, which restores the old value on quit."""
        calls = []
        with mock.patch("subprocess.run", side_effect=self._fake_run(calls, True)):
            self.assertTrue(self.iterm._is_iterm_running())
        self.assertFalse(any(c[:1] == ["pgrep"] for c in calls),
                         "pgrep reports iTerm2 down while it is up")
        calls.clear()
        with mock.patch("subprocess.run", side_effect=self._fake_run(calls, False)):
            self.assertFalse(self.iterm._is_iterm_running())

    def test_apply_phase_writes_typed_defaults_then_relaunches(self):
        calls = []
        with mock.patch("subprocess.run", side_effect=self._fake_run(calls, False)), \
                contextlib.redirect_stdout(io.StringIO()):
            self.iterm.cmd_configure(self._args(
                keys="TabViewType,UseCustomTabBarFontSize,CustomTabBarFontSize"))
        writes = {c[3]: c[4:] for c in calls if c[:2] == ["defaults", "write"]}
        self.assertEqual(writes["TabViewType"], ["-int", "2"])
        self.assertEqual(writes["UseCustomTabBarFontSize"], ["-bool", "true"])
        self.assertEqual(writes["CustomTabBarFontSize"], ["-float", "16"])
        self.assertTrue(any(c[:2] == ["open", "-a"] for c in calls))
        self.assertFalse(self._quit_requested(calls))

    def test_running_hands_off_to_helper_and_quits(self):
        calls, popen = [], []
        with mock.patch("subprocess.run", side_effect=self._fake_run(calls, True)), \
                mock.patch("subprocess.Popen",
                                  side_effect=lambda cmd, *a, **k: popen.append(cmd) or mock.Mock()), \
                contextlib.redirect_stdout(io.StringIO()):
            self.iterm.cmd_configure(self._args(keys="HTMLTabTitles"))
        self.assertEqual(len(popen), 1)
        helper = popen[0][-1]
        self.assertIn("configure --write --yes --tab-style minimal --tab-font-size 16 --tab-vertical-padding 0 --pane-title-bar off --rich-tabs off --keys", helper)
        self.assertIn("HTMLTabTitles", helper)
        self.assertNotIn("pgrep", helper,
                         "the helper would fall through before iTerm2 finished quitting")
        self.assertIn("is running", helper)
        self.assertTrue(self._quit_requested(calls))
        self.assertFalse(any(c[:2] == ["defaults", "write"] for c in calls),
                         "must defer the write to the helper, not write while iTerm2 runs")

    def test_helper_log_path_is_unpredictable_and_owner_only(self):
        """A fixed name under TMPDIR lets another local user pre-create the path
        as a symlink and have the truncating open follow it. mkstemp creates the
        file itself, O_EXCL and 0600, and the printed path is the one it got."""
        calls, popen, tmp = [], [], tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, tmp, True)
        buf = io.StringIO()
        with mock.patch("subprocess.run", side_effect=self._fake_run(calls, True)), \
                mock.patch("subprocess.Popen",
                           side_effect=lambda cmd, *a, **k: popen.append(k) or mock.Mock()), \
                mock.patch.object(tempfile, "tempdir", tmp), \
                contextlib.redirect_stdout(buf):
            self.iterm.cmd_configure(self._args(keys="StatusBarPosition"))
        logs = list(Path(tmp).iterdir())
        self.assertEqual(len(logs), 1)
        self.assertNotEqual(logs[0].name, "beacon-configure.log",
                            "the name must not be derivable in advance")
        self.assertTrue(logs[0].name.startswith("beacon-configure."))
        if sys.platform != "win32":   # POSIX modes only — see StateFilePermissions
            self.assertEqual(stat.S_IMODE(logs[0].stat().st_mode), 0o600)
        self.assertIn(str(logs[0]), buf.getvalue())

    def test_running_declined_queues_for_the_next_quit(self):
        # CLI-22: no answer leaves the layout drifted. Declining the restart
        # queues the settings for the user's own next quit, closing nothing.
        calls = []
        with mock.patch("subprocess.run", side_effect=self._fake_run(calls, True)), \
                mock.patch("subprocess.Popen") as popen, \
                mock.patch.object(self.iterm, "_prompt_tty", return_value=False), \
                contextlib.redirect_stdout(io.StringIO()):
            popen.return_value.pid = os.getpid()
            self.iterm.cmd_configure(self._args(yes=False, keys="StatusBarPosition"))
        self.assertIn("--after-quit", popen.call_args.args[0])
        self.assertFalse(self._quit_requested(calls))
        self.assertFalse(any(c[:2] == ["defaults", "write"] for c in calls))

    def test_no_drift_while_running_names_the_way_past_the_refusal(self):
        """The drift check reads the plist, which a live iTerm2 overwrites from
        memory — so "nothing to write" is not proof the tab strip agrees, and
        refusing without a way forward is the dead end that strands a setting."""
        calls = []
        buf = io.StringIO()
        with mock.patch("subprocess.run", side_effect=self._fake_run(calls, True)), \
                mock.patch.object(self.iterm, "_layout_drift", return_value=[]), \
                contextlib.redirect_stdout(buf):
            self.iterm.cmd_configure(self._args())
        out = buf.getvalue()
        self.assertIn("nothing to write", out)
        self.assertIn("iTerm2 is running", out)
        self.assertIn("--keys", out)
        self.assertFalse(any(c[:2] == ["defaults", "write"] for c in calls))

class RemigrateProfilesLetsITermRepairItsOwn(unittest.TestCase):
    """CLI-19: iTerm2 3.7.0 ships a one-shot migration that flags the saved
    profiles 3.6.x left behind (iTerm2 issue 12806), and a run that left one
    unflagged has already closed the gate. Re-arming it is the whole repair —
    beacon writes the gate and nothing else about the profile list."""

    def setUp(self):
        self.iterm = _load_beacon_iterm()

    def _fake_run(self, calls, running, gate="1"):
        """Stand-in for `subprocess.run` answering the running-check with
        `running` and the migration gate's `defaults read` with `gate`."""
        def run(cmd, *a, **k):
            calls.append(cmd)
            if cmd[:1] == ["osascript"] and "is running" in cmd[-1]:
                return subprocess.CompletedProcess(
                    cmd, 0, stdout="true" if running else "false", stderr="")
            if cmd[:2] == ["defaults", "read"]:
                if gate is None:
                    return subprocess.CompletedProcess(cmd, 1, stdout="", stderr="")
                return subprocess.CompletedProcess(cmd, 0, stdout=gate, stderr="")
            return subprocess.CompletedProcess(cmd, 0, stdout="", stderr="")
        return run

    def _run(self, running=False, gate="1", yes=True):
        calls, popen = [], []
        with mock.patch("subprocess.run", side_effect=self._fake_run(calls, running, gate)), \
                mock.patch("subprocess.Popen",
                           side_effect=lambda cmd, *a, **k: popen.append(cmd) or mock.Mock()), \
                contextlib.redirect_stdout(io.StringIO()):
            self.iterm.cmd_remigrate_profiles(types.SimpleNamespace(yes=yes))
        return calls, popen

    @staticmethod
    def _gate_writes(calls):
        return [c[3:] for c in calls if c[:2] == ["defaults", "write"]]

    @staticmethod
    def _quit_requested(calls) -> bool:
        return any(c[:1] == ["osascript"] and "quit" in c[-1] for c in calls)

    def test_clearing_the_gate_is_the_whole_write(self):
        calls, _ = self._run()
        self.assertEqual(self._gate_writes(calls),
                         [[self.iterm._ITERM_MIGRATION_GATE, "-bool", "false"]])
        self.assertTrue(any(c[:2] == ["open", "-a"] for c in calls),
                        "the migration runs on launch, so iTerm2 has to come back")

    def test_the_profile_list_is_never_touched(self):
        # The repair belongs to iTerm2: it flags the saved profiles itself on
        # the next launch. beacon rewriting `New Bookmarks` would be doing that
        # job for it, destructively and without its knowledge.
        calls, _ = self._run()
        self.assertFalse(any(c[:2] == ["defaults", "import"] for c in calls))
        self.assertFalse(any("Bookmarks" in str(c) for c in calls))

    def test_an_already_armed_migration_is_left_alone(self):
        calls, _ = self._run(gate="0")
        self.assertEqual(self._gate_writes(calls), [])
        self.assertFalse(any(c[:2] == ["open", "-a"] for c in calls))

    def test_an_iterm2_that_never_ran_the_migration_is_left_alone(self):
        # No gate key at all: its default is off, so the next launch migrates
        # without any help.
        calls, _ = self._run(gate=None)
        self.assertEqual(self._gate_writes(calls), [])

    def test_running_defers_the_write_to_the_helper(self):
        calls, popen = self._run(running=True)
        self.assertEqual(self._gate_writes(calls), [],
                         "a write behind a live iTerm2 is discarded on quit")
        self.assertEqual(len(popen), 1)
        helper = popen[0][-1]
        self.assertIn("remigrate-profiles --yes", helper)
        self.assertIn("is running", helper)
        self.assertNotIn("pgrep", helper,
                         "the helper would fall through before iTerm2 finished quitting")
        self.assertTrue(self._quit_requested(calls))

    def test_declining_the_restart_makes_no_changes(self):
        with mock.patch.object(self.iterm, "_prompt_tty", return_value=False):
            calls, popen = self._run(running=True, yes=False)
        self.assertEqual(popen, [])
        self.assertEqual(self._gate_writes(calls), [])
        self.assertFalse(self._quit_requested(calls))

    def test_no_terminal_to_confirm_on_is_a_refusal(self):
        with mock.patch.object(self.iterm, "_prompt_tty", return_value=None):
            with self.assertRaises(SystemExit):
                self._run(running=True, yes=False)

class ITermRelaunchStartsClean(unittest.TestCase):
    """`open` hands the app it launches the caller's whole environment. A
    relaunch run from a Claude Code session would start iTerm2 carrying that
    session's variables (`CLAUDECODE`, `CLAUDE_CODE_SESSION_ID`, its messaging
    token), and every pane opened afterwards inherits them. An empty
    environment gets launchd's per-user one, the same a Dock launch gets."""

    def setUp(self):
        self.iterm = _load_beacon_iterm()

    @staticmethod
    def _fake_run(launches):
        def run(cmd, *a, **k):
            if cmd[:2] == ["open", "-a"]:
                launches.append(k)
            out = ""
            if cmd[:1] == ["osascript"] and "is running" in cmd[-1]:
                out = "false"
            elif cmd[:2] == ["defaults", "read"]:
                out = "1"
            return subprocess.CompletedProcess(cmd, 0, stdout=out, stderr="")
        return run

    def _launches(self, relaunch):
        launches = []
        with mock.patch.dict(os.environ, {"CLAUDECODE": "1", "CLAUDE_CODE_SESSION_ID": "abc"}), \
                mock.patch("subprocess.run", side_effect=self._fake_run(launches)), \
                mock.patch.object(self.iterm, "_export_prefs", return_value="/backup.plist"), \
                contextlib.redirect_stdout(io.StringIO()):
            relaunch()
        self.assertEqual(len(launches), 1, "expected exactly one iTerm2 launch")
        return launches[0]

    def test_every_relaunch_passes_an_empty_environment(self):
        paths = {
            "configure --write": lambda: self.iterm._apply_layout([]),
            "remigrate-profiles": lambda: self.iterm.cmd_remigrate_profiles(
                types.SimpleNamespace(yes=True)),
            "reset-layout --write": lambda: self.iterm._reset_write(
                types.SimpleNamespace(write=True, yes=True)),
        }
        for name, relaunch in paths.items():
            with self.subTest(name):
                self.assertEqual(self._launches(relaunch).get("env"), {})

class LayoutAdviceNamesTheFrontDoor(unittest.TestCase):
    """CLI-18/CMD-28: `beacon` is the only interface a user types, so the advice
    the CLI prints names `beacon layout` whenever the plugin fronts it."""

    def setUp(self):
        self.iterm = _load_beacon_iterm()

    def test_defaults_to_its_own_invocation(self):
        with mock.patch.dict(os.environ, {}, clear=True):
            self.assertEqual(self.iterm._advertised_command(), "beacon-iterm configure")

    def test_plugin_supplied_name_wins(self):
        with mock.patch.dict(os.environ, {"BEACON_LAYOUT_COMMAND": "beacon layout"}):
            self.assertEqual(self.iterm._advertised_command(), "beacon layout")

    def test_drift_advice_carries_it(self):
        def fake_run(cmd, *a, **k):
            return subprocess.CompletedProcess(cmd, 1, stdout="", stderr="")
        buf = io.StringIO()
        with mock.patch("subprocess.run", side_effect=fake_run), \
                mock.patch.dict(os.environ, {"BEACON_LAYOUT_COMMAND": "beacon layout"}), \
                contextlib.redirect_stdout(buf), \
                self.assertRaises(SystemExit):
            self.iterm.cmd_configure(types.SimpleNamespace(write=False, yes=False, keys=None, tab_style="minimal", tab_font_size=16, tab_vertical_padding=0, pane_title_bar="off", rich_tabs="off"))
        self.assertIn("beacon layout --write", buf.getvalue())
        self.assertNotIn("beacon-iterm", buf.getvalue())


class AncestorTtyResolution(unittest.TestCase):
    """`_ancestor_tty` finds the pty to write OSC to when the process has no
    controlling terminal of its own — Claude Code spawns hook and Bash-tool
    subprocesses detached from theirs, so `/dev/tty` is ENXIO and every painted
    surface depends on this walk landing on an ancestor's pty."""

    def setUp(self):
        self.iterm = _load_beacon_iterm()

    def _ps(self, tree, calls=None):
        """Stand-in for `ps`, answering either invocation shape so the same
        assertions hold whether the walk asks per-pid or reads the tree once:
          per-pid    `ps -o tt=,ppid= -p <pid>`  -> "<tt> <ppid>"
          whole-tree `ps -eo pid=,ppid=,tt=`     -> "<pid> <ppid> <tt>" per row
        `tree` maps pid -> (ppid, tt), where tt is "??" for no terminal.
        """
        def run(argv, *a, **k):
            if calls is not None:
                calls.append(list(argv))
            flags = list(argv[1:])
            if "-p" in flags:
                pid = int(flags[flags.index("-p") + 1])
                if pid not in tree:
                    return subprocess.CompletedProcess(argv, 1, stdout="", stderr="")
                ppid, tt = tree[pid]
                return subprocess.CompletedProcess(
                    argv, 0, stdout=f"{tt} {ppid}\n", stderr="")
            rows = "".join(f"{p} {pp} {tt}\n" for p, (pp, tt) in sorted(tree.items()))
            return subprocess.CompletedProcess(argv, 0, stdout=rows, stderr="")
        return run

    @contextlib.contextmanager
    def _tree(self, tree, pid=100, devices=(), calls=None):
        """Run with `tree` as the process table, `pid` as our own pid, and only
        the ttys in `devices` present under /dev."""
        real_exists = os.path.exists

        def exists(path):
            if str(path).startswith("/dev/tty"):
                return str(path) in devices
            return real_exists(path)

        with mock.patch("subprocess.run", side_effect=self._ps(tree, calls)), \
                mock.patch.object(self.iterm.os, "getpid", return_value=pid), \
                mock.patch.object(self.iterm.os.path, "exists", side_effect=exists):
            yield

    def test_uses_the_processes_own_terminal_when_it_has_one(self):
        tree = {100: (50, "s001"), 50: (1, "??")}
        with self._tree(tree, devices=("/dev/ttys001",)):
            self.assertEqual(self.iterm._ancestor_tty(), "/dev/ttys001")

    def test_walks_up_to_the_first_ancestor_with_a_terminal(self):
        tree = {100: (90, "??"), 90: (80, "??"), 80: (1, "s004")}
        with self._tree(tree, devices=("/dev/ttys004",)):
            self.assertEqual(self.iterm._ancestor_tty(), "/dev/ttys004")

    def test_keeps_walking_past_an_ancestor_whose_device_is_gone(self):
        # A tt column naming a device that no longer exists must not end the
        # walk — the pty above it is still a live target.
        tree = {100: (90, "??"), 90: (80, "s004"), 80: (1, "s007")}
        with self._tree(tree, devices=("/dev/ttys007",)):
            self.assertEqual(self.iterm._ancestor_tty(), "/dev/ttys007")

    def test_gives_up_at_the_top_of_the_tree(self):
        tree = {100: (90, "??"), 90: (1, "??")}
        with self._tree(tree, devices=("/dev/ttys001",)):
            self.assertIsNone(self.iterm._ancestor_tty())

    def test_gives_up_when_no_ancestor_device_exists(self):
        tree = {100: (90, "s001"), 90: (1, "s002")}
        with self._tree(tree, devices=()):
            self.assertIsNone(self.iterm._ancestor_tty())

    def test_a_cycle_in_the_tree_terminates(self):
        # Self-parenting and loops are possible in a racing process table; the
        # walk must not spin.
        tree = {100: (90, "??"), 90: (100, "??")}
        with self._tree(tree, devices=()):
            self.assertIsNone(self.iterm._ancestor_tty())

    def test_returns_none_when_ps_cannot_be_run(self):
        with mock.patch("subprocess.run", side_effect=OSError("no ps")):
            self.assertIsNone(self.iterm._ancestor_tty())

    def test_returns_none_when_ps_exits_nonzero(self):
        def failing(argv, *a, **k):
            return subprocess.CompletedProcess(argv, 1, stdout="", stderr="boom")
        with mock.patch("subprocess.run", side_effect=failing):
            self.assertIsNone(self.iterm._ancestor_tty())

    def test_asks_only_about_the_ancestors_it_walks(self):
        # Targeted queries, never the whole process table: `ps -e` formats every
        # process on the box and measures ~2.5x worse than the two extra spawns
        # it would save, since the walk is only a few levels deep.
        calls = []
        tree = {100: (90, "??"), 90: (80, "??"), 80: (70, "s004"), 70: (1, "s009")}
        with self._tree(tree, devices=("/dev/ttys004",), calls=calls):
            self.assertEqual(self.iterm._ancestor_tty(), "/dev/ttys004")
        self.assertTrue(all("-p" in c for c in calls),
                        f"expected per-ancestor queries, got {calls}")
        # Stops at the match: pid 70 is never asked about.
        self.assertEqual([c[c.index("-p") + 1] for c in calls], ["100", "90", "80"])

    def test_a_cycle_costs_one_query_per_distinct_process(self):
        # Without a seen-set a loop burns the full 32-iteration cap, and each
        # iteration is a spawn.
        calls = []
        tree = {100: (90, "??"), 90: (100, "??")}
        with self._tree(tree, devices=(), calls=calls):
            self.assertIsNone(self.iterm._ancestor_tty())
        self.assertEqual(len(calls), 2, f"expected 2 ps spawns, got {len(calls)}")


def _base_state() -> dict:
    """Default state dict acceptable to apply(). Tests override individual fields.

    `mode`, `activity`, and `planning` are separate keys because they are separate
    axes: a test wanting "releasing, planning, and blocked on the user" sets all
    three, which is the whole point of the split.
    """
    return {
        "project": "acme/widget", "project_provider": "git-remote",
        "task": "", "task_provider": None,
        "mode": "dev", "note": "",
        "activity": "idle",
        "planning": False,
        "pending_attention": False,
    }


class ErrorLog(unittest.TestCase):
    """The error log exists because every external call beacon makes is
    swallowed (NFR-06), so a persistent failure is otherwise invisible."""

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.data_dir = Path(self._tmp.name)
        self.beacon = _load_beacon(self.data_dir)

    def test_log_error_writes_one_parseable_line(self):
        self.beacon.log_error("cli.set-name", "boom", exit_code=3)
        rows = self.beacon.read_error_log()
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["op"], "cli.set-name")
        self.assertEqual(rows[0]["detail"], "boom")
        self.assertEqual(rows[0]["exit"], 3)
        self.assertTrue(rows[0]["at"].endswith("Z"))

    def test_detail_is_flattened_to_one_line(self):
        """Concurrent sessions append to one file, so a record must never span
        lines — a multi-line stderr would corrupt every later parse."""
        self.beacon.log_error("cli.focus", "line one\nline two\n\tindented")
        raw = (self.data_dir / "logs" / "errors.log").read_text()
        self.assertEqual(len(raw.strip().splitlines()), 1)
        self.assertEqual(self.beacon.read_error_log()[0]["detail"],
                         "line one line two indented")

    def test_detail_is_capped(self):
        self.beacon.log_error("cli.render", "x" * 5000)
        self.assertLessEqual(len(self.beacon.read_error_log()[0]["detail"]),
                             self.beacon._ERRORS_LOG_MAX_DETAIL)

    def test_log_is_trimmed_to_the_tail_when_it_grows(self):
        for i in range(4000):
            self.beacon.log_error("cli.render", f"failure {i}")
        size = (self.data_dir / "logs" / "errors.log").stat().st_size
        self.assertLessEqual(size, self.beacon._ERRORS_LOG_MAX_BYTES)
        rows = self.beacon.read_error_log()
        self.assertIn("failure 3999", rows[-1]["detail"])

    def test_unparseable_lines_are_skipped(self):
        self.beacon.log_error("cli.render", "real")
        log = self.data_dir / "logs" / "errors.log"
        with open(log, "a") as fh:
            fh.write("{torn half-written line\n")
        rows = self.beacon.read_error_log()
        self.assertEqual([r["detail"] for r in rows], ["real"])

    def test_missing_log_reads_as_empty(self):
        self.assertEqual(self.beacon.read_error_log(), [])

    def test_cli_logs_a_nonzero_exit_with_its_stderr(self):
        """The failure that motivated the log was a nonzero exit, not a thrown
        exception — `_cli` passes check=False, so only returncode catches it."""
        def fake_run(cmd, *a, **k):
            return subprocess.CompletedProcess(cmd, 1, stdout=b"",
                                               stderr=b"set-name: no session (3)")
        with mock.patch("subprocess.run", side_effect=fake_run):
            self.beacon._cli("set-name", "guid", "name")
        rows = self.beacon.read_error_log()
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["op"], "cli.set-name")
        self.assertEqual(rows[0]["exit"], 1)
        self.assertIn("no session (3)", rows[0]["detail"])

    def test_cli_logs_an_exception(self):
        with mock.patch("subprocess.run", side_effect=OSError("no python3")):
            self.beacon._cli("render")
        rows = self.beacon.read_error_log()
        self.assertEqual(rows[0]["op"], "cli.render")
        self.assertIn("no python3", rows[0]["detail"])

    def test_cli_logs_nothing_on_success(self):
        def fake_run(cmd, *a, **k):
            return subprocess.CompletedProcess(cmd, 0, stdout=b"", stderr=b"")
        with mock.patch("subprocess.run", side_effect=fake_run):
            self.beacon._cli("render")
        self.assertEqual(self.beacon.read_error_log(), [])

    def test_a_throwing_provider_is_recorded(self):
        """NFR-05 keeps a throwing provider from blocking the chain; without a
        record the chain silently resolves to a lower tier forever."""
        def boom():
            raise RuntimeError("gh exploded")
        val, name = self.beacon.chain([("gh-pr", boom), ("fallback", lambda: "x")])
        self.assertEqual((val, name), ("x", "fallback"))
        rows = self.beacon.read_error_log()
        self.assertEqual(rows[0]["op"], "provider.gh-pr")
        self.assertIn("gh exploded", rows[0]["detail"])


class Doctor(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.data_dir = Path(self._tmp.name)
        self.beacon = _load_beacon(self.data_dir)
        # The iTerm2 section shells out to osascript; these tests are about the
        # report, not the adapter, so stand the adapter down.
        for name in ("_is_iterm_installed", "_is_iterm_running"):
            pt = mock.patch.object(self.beacon, name, return_value=False)
            pt.start()
            self.addCleanup(pt.stop)
        # The entry-point row reads $HOME, which these tests do not own — on a
        # developer box with real drift every unrelated assertion here would
        # fail on a true finding. The tests that are about the row set it.
        self._drift(({}, {}))

    def _drift(self, value):
        pt = mock.patch.object(self.beacon, "_freshness_drift",
                               return_value=value)
        pt.start()
        self.addCleanup(pt.stop)

    def _run(self, **kw):
        args = types.SimpleNamespace(**{"since": "7d", "json": False, **kw})
        buf = io.StringIO()
        code = 0
        try:
            with contextlib.redirect_stdout(buf):
                self.beacon.cmd_doctor(args)
        except SystemExit as e:
            code = e.code
        return code, buf.getvalue()

    def test_clean_install_reports_no_errors_and_exits_zero(self):
        code, out = self._run()
        self.assertEqual(code, 0)
        self.assertIn("none recorded", out)

    def test_entry_points_reaching_this_install_pass(self):
        code, out = self._run()
        self.assertEqual(code, 0)
        self.assertIn("entry points", out)
        self.assertIn(f"all reach {self.beacon.PLUGIN_ROOT}", out)

    def test_drifted_entry_points_fail_the_check_and_name_the_path(self):
        """The row `doctor` owes over the SessionStart banner: which path is
        pinned, not that one is."""
        old = Path("/nope/beacon/2.11.0/scripts/beacon")
        self._drift(({}, {old: [("the .zshrc shell integration",
                                 self.beacon._SHELL_SURFACE)]}))
        code, out = self._run()
        self.assertEqual(code, 1)
        self.assertIn("the .zshrc line runs an older install", out)
        self.assertIn(str(old), out)
        self.assertIn("/beacon:install-beacon", out)

    def test_recorded_errors_are_grouped_with_a_count(self):
        for _ in range(3):
            self.beacon.log_error("cli.set-name", "no session (3)", exit_code=1)
        self.beacon.log_error("provider.gh-pr", "timeout")
        code, out = self._run()
        self.assertEqual(code, 1)
        self.assertIn("cli.set-name", out)
        self.assertIn("×3", out)
        self.assertIn("provider.gh-pr", out)

    def test_a_known_signature_carries_advice(self):
        self.beacon.log_error("cli.set-name", "no session (3)", exit_code=1)
        _, out = self._run()
        self.assertIn("tab label", out)

    def test_advice_falls_back_to_the_op_prefix(self):
        self.beacon.log_error("osascript.app-path", "timed out")
        _, out = self._run()
        self.assertIn("Automation", out)

    def test_since_window_filters_old_entries(self):
        self.beacon.log_error("cli.render", "ancient")
        log = self.data_dir / "logs" / "errors.log"
        log.write_text(log.read_text().replace(
            json.loads(log.read_text())["at"], "2001-01-01T00:00:00Z"))
        code, out = self._run(since="1d")
        self.assertEqual(code, 0)
        self.assertIn("none recorded", out)

    def test_json_carries_checks_and_errors(self):
        self.beacon.log_error("cli.render", "boom")
        code, out = self._run(json=True)
        payload = json.loads(out)
        self.assertTrue(payload["checks"])
        self.assertEqual(payload["errors"][0]["detail"], "boom")
        self.assertTrue(payload["log"].endswith("errors.log"))

    def test_json_fails_the_run_as_the_text_does(self):
        # DIAG-07: the JSON form is the one a health check reads, so it has to
        # carry the exit status too.
        code, _ = self._run(json=True)
        self.assertEqual(code, 0)
        self.beacon.log_error("cli.render", "boom")
        code, _ = self._run(json=True)
        self.assertEqual(code, 1)

    def test_an_unreadable_prefs_domain_is_logged_not_raised(self):
        failed = subprocess.CompletedProcess([], 1, stdout=b"", stderr=b"no domain")
        with mock.patch.object(self.beacon.subprocess, "run", return_value=failed):
            self.assertIsNone(self.beacon._iterm_prefs())
        entry = self.beacon.read_error_log()[-1]
        self.assertEqual((entry["op"], entry.get("exit")), ("doctor.iterm-prefs", 1))

    def test_adapterless_box_is_not_a_failure(self):
        """iTerm2 is optional by design (NFR-06) — the sessions view is the
        terminal-agnostic half."""
        checks = self.beacon._doctor_checks()
        adapter = [c for c in checks if c["name"] == "adapter"][0]
        self.assertEqual(adapter["status"], self.beacon._DOCTOR_OK)


class ErrorLogCreatedEagerly(unittest.TestCase):
    """`doctor` prints the log's path, so the path has to be one the reader can
    open. A log that appears only once something has already failed is absent at
    exactly the moment someone goes looking for it."""

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.data_dir = Path(self._tmp.name)
        self.beacon = _load_beacon(self.data_dir)

    def test_initialization_creates_an_empty_log(self):
        self.beacon.ensure_initialized()
        self.assertTrue(self.beacon.ERRORS_LOG.exists())
        self.assertEqual(self.beacon.read_error_log(), [])

    def test_initialization_does_not_truncate_an_existing_log(self):
        self.beacon.log_error("cli.render", "earlier failure")
        self.beacon._initialized = False
        self.beacon.ensure_initialized()
        self.assertEqual([r["detail"] for r in self.beacon.read_error_log()],
                         ["earlier failure"])

    def test_doctor_names_an_absent_log_as_absent(self):
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf), \
                mock.patch.object(self.beacon, "_is_iterm_installed", return_value=False):
            try:
                self.beacon.cmd_doctor(types.SimpleNamespace(since="7d", json=False))
            except SystemExit:
                pass
        self.assertIn("not created yet", buf.getvalue())

    def test_doctor_does_not_create_the_state_dir_it_checks(self):
        """Its own state check would be tautological if it initialized first."""
        with mock.patch.object(self.beacon, "_is_iterm_installed", return_value=False):
            checks = self.beacon._doctor_checks()
        state = [c for c in checks if c["name"] == "state"][0]
        self.assertEqual(state["status"], self.beacon._DOCTOR_WARN)
        self.assertFalse(self.beacon.STATE_DIR.exists())


class ItermHandleGuard(unittest.TestCase):
    """The `iterm_session_id` state file is bytes on disk, and two plugin-side
    readers put it somewhere a quote is dangerous: `_iterm_session_reachable`
    interpolates it into AppleScript, and `doctor` prints it to a terminal.
    Both check it against ITERM_GUID_RE first."""

    INJECTION = '''" & (do shell script "touch /tmp/pwned") & "'''

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.beacon = _load_beacon(Path(self._tmp.name))
        self.beacon.STATE_DIR.mkdir(parents=True, exist_ok=True)

    def test_injected_handle_never_reaches_osascript(self):
        with mock.patch.object(self.beacon.subprocess, "run") as run:
            found, why = self.beacon._iterm_session_reachable(self.INJECTION)
        run.assert_not_called()
        self.assertFalse(found)
        self.assertEqual(why, "not a session id")

    def test_empty_handle_never_reaches_osascript(self):
        with mock.patch.object(self.beacon.subprocess, "run") as run:
            found, _ = self.beacon._iterm_session_reachable("")
        run.assert_not_called()
        self.assertFalse(found)

    def test_well_formed_handle_is_probed(self):
        with mock.patch.object(
                self.beacon.subprocess, "run",
                return_value=mock.Mock(returncode=0, stdout="found", stderr="")) as run:
            found, _ = self.beacon._iterm_session_reachable("ABC-123")
        self.assertTrue(found)
        self.assertEqual(run.call_args.args[0][0], "osascript")
        self.assertIn('set theID to "ABC-123"', run.call_args.args[0][2])

    def test_focus_refuses_an_injected_handle_without_spawning_the_cli(self):
        (self.beacon.STATE_DIR / "abcdef01.iterm_session_id").write_text(self.INJECTION)
        with mock.patch.object(self.beacon.subprocess, "run") as run:
            ok, msg = self.beacon._focus_session("abcdef01")
        run.assert_not_called()
        self.assertFalse(ok)
        # A handle that fails the shape check is no handle, so the answer is the
        # same one an unrecorded handle gets.
        self.assertEqual(msg, "not focusable")

    def test_payload_and_focus_agree_about_a_bad_handle(self):
        # Both go through _read_iterm_handle, so the dashboard cannot be shown a
        # focus button for a session /focus would then refuse.
        (self.beacon.STATE_DIR / "abcdef01.anchor.project").write_text("p")
        (self.beacon.STATE_DIR / "abcdef01.iterm_session_id").write_text(self.INJECTION)
        rec = next(s for s in self.beacon.collect_sessions(None)["sessions"]
                   if s["hash"] == "abcdef01")
        self.assertFalse(rec["focusable"])
        self.assertFalse(self.beacon._focus_session("abcdef01")[0])

    def test_a_malformed_env_handle_is_not_recorded(self):
        with mock.patch.dict(os.environ, {"ITERM_SESSION_ID": "w1t0p0:" + self.INJECTION}):
            self.beacon._record_focus_handle()
        self.assertIsNone(self.beacon.read_state("iterm_session_id"))

    def test_doctor_reports_a_bad_handle_without_quoting_it(self):
        self.beacon.write_state("iterm_session_id", self.INJECTION)
        with mock.patch.object(self.beacon, "_is_iterm_installed", return_value=True), \
                mock.patch.object(self.beacon, "_is_iterm_running", return_value=True), \
                mock.patch.object(self.beacon, "_iterm_version",
                                  return_value=("3.7.10", (3, 7, 10))), \
                mock.patch.object(self.beacon.subprocess, "run",
                                  return_value=mock.Mock(returncode=0, stdout="", stderr="")) as run:
            checks = self.beacon._doctor_checks()
        # doctor shells out for other checks (`git rev-parse`, `git status`); what must not
        # happen is an osascript carrying the handle.
        self.assertEqual(
            [c for c in run.call_args_list if c.args and c.args[0][:1] == ["osascript"]], [])
        pane = [c for c in checks if c["name"] == "this pane"][0]
        self.assertEqual(pane["status"], self.beacon._DOCTOR_BAD)
        self.assertIn("not a session id", pane["detail"])
        self.assertNotIn("do shell script", pane["detail"])


class ProfilesShadowedBySavedCopies(unittest.TestCase):
    """iTerm2 3.7.0 stopped reading the `Dynamic` tag and started reading an
    `Is Dynamic Profile` key its loader writes. Profiles it saved before the
    upgrade carry the tag alone, so the loader reads each file, finds what it
    now takes for an ordinary profile already holding that Guid, and skips it.
    The files then say one thing and the panes another, and every surface
    beacon renders through a profile is frozen at whatever was last loaded."""

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.beacon = _load_beacon(Path(tmp.name))
        _no_iterm_prefs(self, self.beacon)
        home = tempfile.TemporaryDirectory()
        self.addCleanup(home.cleanup)
        patcher = mock.patch("pathlib.Path.home", return_value=Path(home.name))
        patcher.start()
        self.addCleanup(patcher.stop)
        self.profiles = (Path(home.name) / "Library" / "Application Support"
                         / "iTerm2" / "DynamicProfiles")
        ok, msg = self.beacon.install_dynamic_profile()
        self.assertTrue(ok, msg)
        self.want = {self.beacon.BASE_PROFILE_NAME}

    def _guid(self, stem):
        return json.loads((self.profiles / f"{stem}.json").read_text())["Profiles"][0]["Guid"]

    def _prefs(self, saved, migrated=True):
        prefs = {"New Bookmarks": saved}
        if migrated:
            prefs[self.beacon._ITERM_DYNAMIC_FLAG_MIGRATION] = True
        return prefs

    def _saved(self, stem, dynamic):
        # What iTerm2 persists for a profile it loaded from a file: 3.6.x wrote
        # the tag, 3.7.0 writes the key, and only the key is read back.
        entry = {"Guid": self._guid(stem), "Name": stem, "Tags": ["beacon", "Dynamic"],
                 "Dynamic Profile Filename": str(self.profiles / f"{stem}.json")}
        if dynamic:
            entry[self.beacon._ITERM_PROFILE_IS_DYNAMIC] = True
        return entry

    def _check(self, prefs):
        with mock.patch.object(self.beacon, "_iterm_prefs", return_value=prefs):
            return self.beacon._doctor_profiles_shadowed(self.profiles, self.want)

    def test_profiles_iterm_marked_dynamic_are_loading(self):
        result = self._check(self._prefs([self._saved(s, True) for s in self.want]))
        self.assertEqual(result[0], self.beacon._DOCTOR_OK, result[1])

    def test_saved_copies_without_the_key_shadow_their_files(self):
        status, detail = self._check(
            self._prefs([self._saved(s, False) for s in self.want]))
        self.assertEqual(status, self.beacon._DOCTOR_BAD)
        for stem in self.want:
            self.assertIn(stem, detail)
        # The remedy is the command that lets iTerm2 repair it — a re-render on
        # its own has nowhere to land.
        self.assertIn(self.beacon.REMIGRATE_COMMAND, detail)

    def test_an_iterm2_that_never_ran_370_is_not_checked(self):
        # There the key is absent from every profile, so its absence carries no
        # finding — reporting one would fail every install on an older iTerm2.
        self.assertIsNone(self._check(
            self._prefs([self._saved(s, False) for s in self.want], migrated=False)))

    def test_unreadable_prefs_are_not_a_finding(self):
        self.assertIsNone(self._check(None))

    def test_a_profile_that_is_not_beacon_s_is_left_alone(self):
        saved = [self._saved(s, True) for s in self.want]
        saved.append({"Guid": "not-a-beacon-guid", "Name": "Default"})
        result = self._check(self._prefs(saved))
        self.assertEqual(result[0], self.beacon._DOCTOR_OK, result[1])


class DevInstallMarker(unittest.TestCase):
    """A working tree and a marketplace install report the same manifest
    version, so nothing distinguishes an unreleased beacon from a released one
    until the version string says so."""

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.data_dir = Path(self._tmp.name)
        self.beacon = _load_beacon(self.data_dir)

    def test_a_working_tree_is_a_dev_install(self):
        """The suite runs from the repo, which has a git dir."""
        self.assertTrue(self.beacon._is_dev_install())

    def test_an_extracted_install_is_not(self):
        installed = self.data_dir / "installed"
        (installed / ".claude-plugin").mkdir(parents=True)
        (installed / ".claude-plugin" / "plugin.json").write_text('{"version": "9.9.9"}')
        with mock.patch.object(self.beacon, "PLUGIN_ROOT", installed):
            self.assertFalse(self.beacon._is_dev_install())
            self.assertEqual(self.beacon._version_display(), "9.9.9")

    def _fake_git(self, sha="da64585", porcelain=""):
        def fake_run(cmd, *a, **k):
            out = sha if "rev-parse" in cmd else porcelain
            return subprocess.CompletedProcess(cmd, 0, stdout=f"{out}\n", stderr="")
        return fake_run

    def test_a_dev_version_carries_the_marker_and_the_ref(self):
        with mock.patch.object(self.beacon, "_is_dev_install", return_value=True), \
                mock.patch.object(self.beacon, "_plugin_version", return_value="2.6.1"), \
                mock.patch("subprocess.run", side_effect=self._fake_git()):
            self.assertEqual(self.beacon._version_display(), "2.6.1-dev.gda64585")

    def test_a_modified_tree_is_marked_dirty(self):
        with mock.patch.object(self.beacon, "_is_dev_install", return_value=True), \
                mock.patch.object(self.beacon, "_plugin_version", return_value="2.6.1"), \
                mock.patch("subprocess.run",
                           side_effect=self._fake_git(porcelain=" M scripts/beacon")):
            self.assertEqual(self.beacon._version_display(), "2.6.1-dev.gda64585.dirty")

    def test_the_status_line_carries_no_marker(self):
        """The row is per-session work that varies; an install's version is
        static, so it would cost attention every prompt and say the same thing."""
        with mock.patch.object(self.beacon, "_is_dev_install", return_value=True):
            buf = io.StringIO()
            with contextlib.redirect_stdout(buf), \
                    mock.patch.object(self.beacon.sys, "stdin", io.StringIO("{}")):
                sys.stdout.write("".join(line + "\n" for line in self.beacon._status_lines()))
        self.assertNotIn("dev", buf.getvalue())

    def test_an_unreadable_ref_still_says_dev(self):
        """The marker is the point; the ref is the detail. Losing git must not
        make a dev copy look released."""
        def fake_run(cmd, *a, **k):
            return subprocess.CompletedProcess(cmd, 128, stdout="", stderr="not a git repo")
        with mock.patch.object(self.beacon, "_is_dev_install", return_value=True), \
                mock.patch.object(self.beacon, "_plugin_version", return_value="2.6.1"), \
                mock.patch("subprocess.run", side_effect=fake_run):
            self.assertEqual(self.beacon._version_display(), "2.6.1-dev")
        self.assertEqual(self.beacon.read_error_log()[0]["op"], "git.rev-parse")

    def test_git_probes_run_without_optional_locks(self):
        """#79: a probe the timeout kills must have taken no lock to leave behind."""
        envs = []

        def fake_run(cmd, *a, **k):
            envs.append(k.get("env") or {})
            return subprocess.CompletedProcess(cmd, 0, stdout="da64585\n", stderr="")
        with mock.patch.object(self.beacon, "_is_dev_install", return_value=True), \
                mock.patch.object(self.beacon, "_plugin_version", return_value="2.6.1"), \
                mock.patch("subprocess.run", side_effect=fake_run):
            self.beacon._version_display()
        self.assertEqual(len(envs), 2)
        for env in envs:
            self.assertEqual(env.get("GIT_OPTIONAL_LOCKS"), "0")

    def test_the_status_probe_writes_no_index(self):
        """`git status` writes its index refresh back under .git/index.lock, which
        is the lock a killed probe leaves behind. The probe must not write it."""
        repo = self.data_dir / "repo"
        repo.mkdir()

        def git(*args, env=None):
            subprocess.run(["git", "-C", str(repo), *args], check=True,
                           capture_output=True, text=True, env=env)
        git("init", "-q")
        (repo / "f").write_text("a\n")
        git("add", "f")
        git("-c", "user.email=t@example.com", "-c", "user.name=t", "commit", "-qm", "init")
        index = repo / ".git" / "index"

        def stale_index():
            later = time.time_ns() + 10**9
            os.utime(repo / "f", ns=(later, later))
            return index.stat().st_mtime_ns

        before = stale_index()
        with mock.patch.object(self.beacon, "PLUGIN_ROOT", repo):
            self.beacon._git_read(["status", "--porcelain"], "git.status")
        self.assertEqual(index.stat().st_mtime_ns, before)

        before = stale_index()
        git("status", "--porcelain", env={k: v for k, v in os.environ.items()
                                          if k != "GIT_OPTIONAL_LOCKS"})
        self.assertNotEqual(index.stat().st_mtime_ns, before,
                            "a plain git status should refresh the index, or the "
                            "assertion above proves nothing")

    def test_parsing_a_subcommand_runs_no_version_probe(self):
        """#79: argparse's stock version action takes its string when the parser
        is built, which would put two git probes on every hook and every
        status-line render."""
        with mock.patch.object(self.beacon, "_version_display",
                               side_effect=AssertionError("version probed")) as probe:
            self.beacon._build_parser().parse_args(["show"])
        probe.assert_not_called()

    def test_the_version_flag_prints_the_version(self):
        buf = io.StringIO()
        with mock.patch.object(self.beacon, "_version_display", return_value="2.6.1-dev.gda64585"), \
                contextlib.redirect_stdout(buf), \
                self.assertRaises(SystemExit) as exited:
            self.beacon._build_parser().parse_args(["--version"])
        self.assertEqual(exited.exception.code, 0)
        self.assertEqual(buf.getvalue(), "beacon 2.6.1-dev.gda64585\n")


class SubscribedSkillEntersItsMode(BeaconTest):
    """HOOK-13: a subscribed skill's invocation declares the phase, on both
    shapes the invocation arrives in. anchor has no idea beacon is listening."""

    def _skill_call(self, skill):
        args = mock.Mock(event="PostToolUse")
        payload = json.dumps({"tool_name": "Skill", "tool_input": {"skill": skill}})
        with mock.patch.object(sys, "stdin", io.StringIO(payload)):
            self.beacon.cmd_hook(args)

    def _typed(self, prompt):
        args = mock.Mock(event="UserPromptSubmit")
        with mock.patch.object(sys, "stdin", io.StringIO(json.dumps({"prompt": prompt}))):
            self.beacon.cmd_hook(args)

    def test_the_agent_invoking_it_enters_release(self):
        self._skill_call("anchor:release")
        self.assertEqual(self.beacon.read_mode()[0], "release")

    def test_the_user_typing_it_enters_release(self):
        # The shape the retired HOOK-11 subscriber never saw: a typed slash
        # command fires no Skill tool call at all.
        self._typed("/anchor:release")
        self.assertEqual(self.beacon.read_mode()[0], "release")

    def test_the_bare_name_enters_release(self):
        self._typed("/release minor")
        self.assertEqual(self.beacon.read_mode()[0], "release")

    def test_an_unsubscribed_skill_declares_nothing(self):
        self._skill_call("anchor:commit")
        self.assertEqual(self.beacon.read_mode()[0], self.beacon.DEV_MODE)

    def test_mentioning_the_command_declares_nothing(self):
        self._typed("run /anchor:release once the pipeline is green")
        self.assertEqual(self.beacon.read_mode()[0], self.beacon.DEV_MODE)

    def test_a_longer_name_sharing_the_prefix_declares_nothing(self):
        self._typed("/releases")
        self.assertEqual(self.beacon.read_mode()[0], self.beacon.DEV_MODE)

    def test_it_leaves_pause_the_way_the_prompt_does(self):
        # Auto-resume runs first on this prompt; the declaration outlives it.
        self.beacon.write_mode("pause", "waiting for VPN")
        self._typed("/anchor:release")
        self.assertEqual(self.beacon.read_mode(), ("release", ""))

    def test_re_entry_keeps_a_note_already_set(self):
        # Both hooks can fire for one invocation and the skill can be invoked
        # twice, so the reaction must be safe to repeat (RES-07).
        self.beacon.write_mode("release", "2.8.0")
        self._skill_call("anchor:release")
        self._typed("/anchor:release")
        self.assertEqual(self.beacon.read_mode(), ("release", "2.8.0"))

    def test_the_activity_axis_is_untouched(self):
        # RES-06: declaring a mode says nothing about what the hooks observed.
        self._typed("/anchor:release")
        self.assertEqual(self.beacon.read_activity(), "working")


if __name__ == "__main__":
    unittest.main()


class AnnouncedCrUrl(BeaconTest):
    """PROV-07 tier 0 — the CR a sibling announced during this session.

    The near-misses matter as much as the match: a subscriber that quietly stops
    matching is indistinguishable from an event that never fired, which is the
    failure the suite's interop contract names.
    """

    URL = "https://github.com/o/r/pull/88"
    TITLE = "Announce the CR anchor opens"

    def _line(self, key="cr.created", **body):
        body.setdefault("uri", self.URL)
        return f"codes.bridgeai.anchor/{key} " + json.dumps(body)

    def _observe(self, stdout, cwd="/tmp/proj"):
        """Run the PostToolUse reader over one tool output."""
        with mock.patch.object(self.beacon, "find_project_root",
                               side_effect=lambda p: Path(str(p))):
            self.beacon._read_announcements(
                {"cwd": cwd, "tool_response": {"stdout": stdout}})

    def _resolve(self, cwd="/tmp/proj"):
        with mock.patch.object(self.beacon, "find_project_root",
                               side_effect=lambda p: Path(str(p))):
            return self.beacon._announced_cr_url(Path(cwd))

    # --- both keys reach it -------------------------------------------------
    #
    # anchor announces one or the other per run, so watching only cr.updated
    # would miss every freshly opened CR.

    def test_records_a_created_announcement(self):
        self._observe(self._line("cr.created", title=self.TITLE))
        self.assertEqual(self._resolve(), (self.URL, self.TITLE))

    def test_records_an_updated_announcement(self):
        self._observe(self._line("cr.updated", title=self.TITLE))
        self.assertEqual(self._resolve(), (self.URL, self.TITLE))

    def test_nothing_recorded_before_any_announcement(self):
        self.assertEqual(self._resolve(), ("", ""))

    # --- the label ----------------------------------------------------------

    def test_label_prefers_the_announced_title(self):
        # What the forge probe two tiers down would have produced. Tier 0
        # outranks it, so a bare "#88" here would have been a downgrade.
        self._observe(self._line(title=self.TITLE))
        self.assertEqual(self._resolve()[1], self.TITLE)

    def test_label_falls_back_to_the_ref_from_the_url(self):
        # cr.updated reads its title back from the forge and can arrive empty.
        self._observe(self._line("cr.updated", title=""))
        self.assertEqual(self._resolve(), (self.URL, "#88"))

    def test_label_falls_back_with_no_title_field_at_all(self):
        self._observe(self._line("cr.updated"))
        self.assertEqual(self._resolve(), (self.URL, "#88"))

    def test_gitlab_ref_derives_from_the_url_too(self):
        url = "https://gitlab.example.com/g/p/-/merge_requests/17"
        self._observe(self._line("cr.updated", uri=url))
        self.assertEqual(self._resolve(), (url, "#17"))

    def test_a_url_carrying_no_ref_yields_an_empty_label(self):
        url = "https://git.example.com/o/r/changes/abc"
        self._observe(self._line("cr.updated", uri=url))
        self.assertEqual(self._resolve(), (url, ""))

    # --- a parsed value is not a safe value ---------------------------------

    def test_control_characters_are_stripped_from_the_title(self):
        # The label becomes OSC-8 link text, and _osc8 interpolates it straight
        # into an escape sequence: a BEL terminates that sequence early and an
        # ESC starts another, both from a string the forge supplied.
        self._observe(self._line(title="ok\x07BEL\x1b[31mESC"))
        label = self._resolve()[1]
        self.assertNotIn("\x07", label)
        self.assertNotIn("\x1b", label)
        self.assertEqual(label, "okBEL[31mESC")

    def test_a_newline_in_the_title_is_stripped(self):
        self._observe(self._line(title="line one\nline two"))
        self.assertNotIn("\n", self._resolve()[1])

    def test_the_uri_is_sanitized_as_well(self):
        self._observe(self._line(uri="https://x/1\x1b]8;;evil\x07"))
        self.assertNotIn("\x1b", self._resolve()[0])

    def test_c1_control_characters_are_stripped_too(self):
        # A terminal reads U+009B as CSI and U+009D as OSC, the same as ESC
        # followed by `[` or `]` (bridge.ai SUB-09).
        self._observe(self._line(title="ok\x9b31mCSI\x9d8;;OSC"))
        self.assertEqual(self._resolve()[1], "ok31mCSI8;;OSC")

    # --- the off switches (bridge.ai SWITCH-01..03, SWITCH-06) --------------

    def _repo(self, **config):
        repo = Path(self._tmp.name) / f"repo-{len(config)}-{'-'.join(config)}"
        repo.mkdir()
        subprocess.run(["git", "init", "-q", str(repo)], check=True)
        for name, value in config.items():
            subprocess.run(["git", "-C", str(repo), "config", name, value], check=True)
        return str(repo)

    def test_a_publisher_switch_turns_off_its_keys(self):
        cwd = self._repo(**{"beacon.subscribe.anchor": "false"})
        self._observe(self._line("cr.created", title=self.TITLE), cwd=cwd)
        self.assertEqual(self._resolve(cwd), ("", ""))

    def test_a_key_switch_turns_off_that_key_only(self):
        cwd = self._repo(**{"beacon.subscribe.anchor.cr-created": "false"})
        self._observe(self._line("cr.created", title=self.TITLE), cwd=cwd)
        self.assertEqual(self._resolve(cwd), ("", ""))
        self._observe(self._line("cr.updated", title=self.TITLE), cwd=cwd)
        self.assertEqual(self._resolve(cwd), (self.URL, self.TITLE))

    def test_a_switch_reading_true_leaves_it_on(self):
        cwd = self._repo(**{"beacon.subscribe.anchor": "true"})
        self._observe(self._line("cr.created", title=self.TITLE), cwd=cwd)
        self.assertEqual(self._resolve(cwd), (self.URL, self.TITLE))

    def test_a_directory_outside_any_repository_is_on(self):
        self._observe(self._line("cr.created", title=self.TITLE))
        self.assertEqual(self._resolve(), (self.URL, self.TITLE))

    def test_a_very_long_title_is_capped(self):
        self._observe(self._line(title="x" * 500))
        self.assertLessEqual(len(self._resolve()[1]), 120)

    # --- scope --------------------------------------------------------------

    def test_does_not_answer_for_another_project(self):
        # PROV-07 resolves against the directory it is handed, so a
        # session-scoped CR must not answer for an unrelated checkout.
        self._observe(self._line(), cwd="/tmp/proj")
        self.assertEqual(self._resolve(cwd="/tmp/other"), ("", ""))

    # --- near misses --------------------------------------------------------

    def test_ignores_a_longer_key_sharing_the_prefix(self):
        self._observe(f'codes.bridgeai.anchor/cr.createdagain {{"uri":"{self.URL}"}}')
        self.assertEqual(self._resolve(), ("", ""))

    def test_ignores_the_key_mentioned_mid_line(self):
        self._observe("about to emit " + self._line())
        self.assertEqual(self._resolve(), ("", ""))

    def test_ignores_a_loose_body_no_announcement_introduced(self):
        self._observe(f'{{"uri":"{self.URL}"}}')
        self.assertEqual(self._resolve(), ("", ""))

    def test_skips_a_body_that_will_not_parse(self):
        self._observe("codes.bridgeai.anchor/cr.created {not json")
        self.assertEqual(self._resolve(), ("", ""))

    def test_a_body_that_is_not_an_object_is_skipped(self):
        self._observe('codes.bridgeai.anchor/cr.created ["nope"]')
        self.assertEqual(self._resolve(), ("", ""))

    def test_announcement_without_a_uri_records_nothing(self):
        self._observe(self._line("cr.created", uri="", title=self.TITLE))
        self.assertEqual(self._resolve(), ("", ""))

    def test_empty_body_records_nothing(self):
        self._observe("codes.bridgeai.anchor/cr.created {}")
        self.assertEqual(self._resolve(), ("", ""))

    # --- repetition and ordering -------------------------------------------

    def test_a_later_announcement_supersedes_an_earlier_one(self):
        newer = "https://github.com/o/r/pull/99"
        self._observe(self._line() + "\n" + self._line("cr.updated", uri=newer))
        self.assertEqual(self._resolve()[0], newer)

    def test_repeating_the_same_announcement_is_safe(self):
        self._observe(self._line(title=self.TITLE))
        self._observe(self._line(title=self.TITLE))
        self.assertEqual(self._resolve(), (self.URL, self.TITLE))

    # --- the chain ----------------------------------------------------------

    def test_resolve_url_prefers_it_over_tack_and_the_forge(self):
        self._observe(self._line(title=self.TITLE))
        patches = [
            mock.patch.object(self.beacon, "find_project_root",
                              side_effect=lambda p: Path(str(p))),
            mock.patch.object(self.beacon, "p_branch", return_value="a-branch"),
            mock.patch.object(self.beacon, "_git_remote_url_normalized",
                              return_value="https://github.com/o/r"),
            # Tier 0 must answer without either of these being consulted.
            mock.patch.object(self.beacon, "_tack_url_for",
                              side_effect=AssertionError("tack tier consulted")),
            mock.patch("subprocess.run",
                       side_effect=AssertionError("forge probe ran")),
        ]
        for p in patches: p.start()
        try:
            url, label = self.beacon.resolve_url(Path("/tmp/proj"))
        finally:
            for p in patches: p.stop()
        self.assertEqual((url, label), (self.URL, self.TITLE))


class AnnouncedArtifacts(BeaconTest):
    """STATUS-03: the artifacts a sibling announces reach the row directly.

    The row's other sources answer narrower questions — which URL this branch
    points at, what the bound route holds — so a merge, a filed issue, and a
    published release arrive here or not at all on a session with no route.
    """

    CR = "https://github.com/o/r/pull/88"
    OTHER = "https://github.com/o/r/pull/4"
    ISSUE = "https://github.com/o/r/issues/12"
    RELEASE = "https://github.com/o/r/releases/tag/v2.9.2"

    def _line(self, key, **body):
        return f"codes.bridgeai.anchor/{key} " + json.dumps(body)

    def _observe(self, *lines, cwd="/tmp/proj"):
        """Run the PostToolUse reader over one tool output. tack is on PATH on a
        dev machine, so the landed probe is stubbed rather than left to read the
        author's real routes."""
        with mock.patch.object(self.beacon, "find_project_root",
                               side_effect=lambda p: Path(str(p))), \
             mock.patch.object(self.beacon, "_tack_landed_urls", return_value=set()):
            self.beacon._read_announcements(
                {"cwd": cwd, "tool_response": {"stdout": "\n".join(lines)}})

    def _touch(self, ref, url):
        with mock.patch.object(self.beacon, "_tack_landed_urls", return_value=set()):
            self.beacon._record_deliverable(ref, url, "gh:o/r")

    def _entries(self):
        return self.beacon.read_state_json("deliverables", [])

    def _refs(self):
        return [e["ref"] for e in self._entries()]

    def _delivered(self):
        return [e["ref"] for e in self._entries() if e.get("delivered")]

    # --- each key reaches the row -------------------------------------------

    def test_a_merged_cr_lands_delivered(self):
        self._observe(self._line("cr.merged", uri=self.CR, title="Add a thing",
                                 merged_at="2026-09-02T15:04:05Z", sha="abc1234"))
        self.assertEqual(self._refs(), ["#88"])
        self.assertEqual(self._delivered(), ["#88"])

    def test_a_filed_issue_lands_open(self):
        self._observe(self._line("issue.created", uri=self.ISSUE, title="Bug"))
        self.assertEqual(self._refs(), ["#12"])
        self.assertEqual(self._delivered(), [])

    def test_a_filed_issue_keeps_its_announced_title(self):
        # The row titles it before any forge read lands (STATUS-03 *Titles*).
        self._observe(self._line("issue.created", uri=self.ISSUE, title="Bug"))
        self.assertEqual(self.beacon.read_state_json("announced.filed", []), [self.ISSUE])
        self.assertEqual(self.beacon._read_links()[self.ISSUE]["title"], "Bug")

    def test_an_issue_only_touched_is_not_filed(self):
        self._touch("#12", self.ISSUE)
        self.assertIsNone(self.beacon.read_state_json("announced.filed", None))

    def test_a_published_release_lands_delivered(self):
        self._observe(self._line("release.created", uri=self.RELEASE, tag="v2.9.2"))
        self.assertEqual(self._refs(), ["v2.9.2"])
        self.assertEqual(self._delivered(), ["v2.9.2"])

    # --- a published release ends the release phase (HOOK-13a) -------------

    def test_a_published_release_finishes_the_session(self):
        self.beacon.write_mode("release", "cutting v2.9.2")
        self._observe(self._line("release.created", uri=self.RELEASE, tag="v2.9.2"))
        self.assertEqual(self.beacon.read_mode(), ("done", ""))
        self.assertEqual(self._delivered(), ["v2.9.2"])

    def test_a_published_release_declares_nothing_in_the_dev_cycle(self):
        self._observe(self._line("release.created", uri=self.RELEASE))
        self.assertEqual(self.beacon.read_mode(), (self.beacon.DEV_MODE, ""))

    def test_a_published_release_leaves_another_mode_alone(self):
        self.beacon.write_mode("retro", "what went sideways")
        self._observe(self._line("release.created", uri=self.RELEASE))
        self.assertEqual(self.beacon.read_mode(), ("retro", "what went sideways"))

    def test_other_artifacts_leave_release_mode_alone(self):
        self.beacon.write_mode("release")
        self._observe(self._line("cr.merged", uri=self.CR),
                      self._line("issue.created", uri=self.ISSUE))
        self.assertEqual(self.beacon.read_mode()[0], "release")

    def test_a_release_without_a_uri_leaves_release_mode_alone(self):
        self.beacon.write_mode("release")
        self._observe(self._line("release.created", tag="v2.9.2"))
        self.assertEqual(self.beacon.read_mode()[0], "release")

    def test_a_switched_off_release_leaves_release_mode_alone(self):
        self.beacon.write_mode("release")
        with mock.patch.object(self.beacon, "_switched_off",
                               return_value={"anchor.release-created"}):
            self._observe(self._line("release.created", uri=self.RELEASE))
        self.assertEqual(self.beacon.read_mode()[0], "release")

    def test_a_merge_delivers_a_cr_already_on_the_row(self):
        self._touch("#88", self.CR)
        self.assertEqual(self._delivered(), [])
        self._observe(self._line("cr.merged", uri=self.CR))
        self.assertEqual(self._delivered(), ["#88"])

    def test_the_merge_survives_a_later_re_stamp(self):
        # Every _record_deliverable recomputes `delivered` for every entry, so
        # the announced set has to persist apart from the entries it flags —
        # otherwise the next deliverable the session touches clears the merge.
        self._observe(self._line("cr.merged", uri=self.CR))
        self._touch("#4", self.OTHER)
        self.assertEqual(self._delivered(), ["#88"])

    # --- the two slots stay independent -------------------------------------

    def test_a_merge_does_not_become_the_resolved_cr(self):
        # PROV-07 tier 0 is what the session is about; the row is what it
        # produced. A merge fills one and not the other.
        self._observe(self._line("cr.merged", uri=self.CR))
        self.assertIsNone(self.beacon.read_state_json("announced.cr", None))

    def test_one_output_can_fill_both(self):
        self._observe(self._line("cr.created", uri=self.CR, title="Add a thing"),
                      self._line("issue.created", uri=self.ISSUE, title="Bug"))
        self.assertEqual(self._refs(), ["#12"])
        self.assertEqual(
            self.beacon.read_state_json("announced.cr", {}).get("uri"), self.CR)

    def test_every_artifact_in_one_output_is_recorded(self):
        # Unlike the CR slot, these accumulate: two announcements are two facts,
        # not one superseding the other.
        self._observe(self._line("issue.created", uri=self.ISSUE),
                      self._line("release.created", uri=self.RELEASE))
        self.assertEqual(self._refs(), ["#12", "v2.9.2"])

    # --- near misses --------------------------------------------------------

    def test_a_longer_key_sharing_the_prefix_records_nothing(self):
        self._observe(f'codes.bridgeai.anchor/cr.mergedagain {{"uri":"{self.CR}"}}')
        self.assertEqual(self._refs(), [])

    def test_a_key_beacon_does_not_subscribe_to_records_nothing(self):
        # anchor publishes these; beacon paints no surface from either, so they
        # parse and dispatch nowhere.
        self._observe(self._line("cr.ready", uri=self.CR),
                      self._line("commit.pushed", uri=self.CR, sha="abc1234",
                                 branch="a-branch"))
        self.assertEqual(self._refs(), [])

    def test_a_url_carrying_no_ref_records_nothing(self):
        self._observe(self._line("cr.merged", uri="https://git.example.com/o/r/changes/abc"))
        self.assertEqual(self._refs(), [])

    def test_a_body_that_will_not_parse_is_skipped(self):
        self._observe("codes.bridgeai.anchor/cr.merged {not json")
        self.assertEqual(self._refs(), [])

    def test_an_announcement_without_a_uri_records_nothing(self):
        self._observe(self._line("release.created", tag="v2.9.2"))
        self.assertEqual(self._refs(), [])

    def test_the_key_mentioned_mid_line_records_nothing(self):
        self._observe("about to emit " + self._line("cr.merged", uri=self.CR))
        self.assertEqual(self._refs(), [])

    # --- repetition, sanitation, scope --------------------------------------

    def test_repeating_a_merge_is_safe(self):
        self._observe(self._line("cr.merged", uri=self.CR))
        self._observe(self._line("cr.merged", uri=self.CR))
        self.assertEqual(self._refs(), ["#88"])
        self.assertEqual(self.beacon.read_state_json("announced.delivered", []),
                         [self.CR])

    def test_a_dropped_deliverable_stays_dropped(self):
        # CMD-24: the removal is remembered, and an announcement is one more
        # thing that would otherwise put the entry straight back.
        self.beacon.write_state("deliverables.dropped", json.dumps([self.CR]))
        self._observe(self._line("cr.merged", uri=self.CR))
        self.assertEqual(self._refs(), [])

    def test_control_characters_are_stripped_from_the_uri(self):
        self._observe(self._line("cr.merged", uri=self.CR + "\x1b]8;;evil\x07"))
        self.assertNotIn("\x1b", self._entries()[0]["url"])

    def test_a_fresh_start_clears_what_a_prior_session_announced(self):
        self._observe(self._line("cr.created", uri=self.CR, title="Add a thing"),
                      self._line("cr.merged", uri=self.CR))
        self.beacon._wipe_session_for_fresh_start()
        self.assertIsNone(self.beacon.read_state_json("announced.cr", None))
        self.assertEqual(self.beacon.read_state_json("announced.delivered", []), [])

    def test_a_long_url_is_not_truncated(self):
        # The display cap is the status line's, for titles. A shortened URL is
        # not a shorter link, it is one that resolves somewhere else.
        url = "https://gitlab.example.com/" + "/".join(["group"] * 20) + "/-/merge_requests/17"
        self.assertGreater(len(url), 120)
        self._observe(self._line("cr.merged", uri=url))
        self.assertEqual(self._entries()[0]["url"], url)


class AnnouncedLinkReachesTheRow(BeaconTest):
    """STATUS-02: an announced CR reaches the status line on the hook that
    read it, not at the end of the turn.

    `resolved.url` is what the row renders; its other writer is the per-turn
    chip publish, and PROV-07 resolves tier 0 to this same CR when that runs —
    so this is the same value, one hook earlier.
    """

    URL = "https://github.com/o/r/pull/88"
    TITLE = "Announce the CR anchor opens"

    def _observe(self, key="cr.created", cwd="/tmp/proj", **body):
        body.setdefault("uri", self.URL)
        line = f"codes.bridgeai.anchor/{key} " + json.dumps(body)
        with mock.patch.object(self.beacon, "find_project_root",
                               side_effect=lambda p: Path(str(p))), \
             mock.patch.object(self.beacon, "_tack_landed_urls", return_value=set()):
            self.beacon._read_announcements(
                {"cwd": cwd, "tool_response": {"stdout": line}})

    def _link(self):
        return (self.beacon.read_state("resolved.url") or "",
                self.beacon.read_state("resolved.url_label") or "")

    def _refs(self):
        return [e["ref"] for e in self.beacon.read_state_json("deliverables", [])]

    def test_the_link_is_published_on_the_announcement(self):
        self.beacon.write_state("anchor.cwd", "/tmp/proj")
        self._observe(title=self.TITLE)
        self.assertEqual(self._link(), (self.URL, self.TITLE))

    def test_the_ref_lands_on_the_row_too(self):
        self.beacon.write_state("anchor.cwd", "/tmp/proj")
        self._observe(title=self.TITLE)
        self.assertEqual(self._refs(), ["#88"])

    def test_the_label_falls_back_to_the_ref(self):
        # cr.updated reads its title back from the forge and can arrive empty.
        self.beacon.write_state("anchor.cwd", "/tmp/proj")
        self._observe(key="cr.updated", title="")
        self.assertEqual(self._link(), (self.URL, "#88"))

    def test_a_cr_announced_in_another_checkout_does_not_take_the_link(self):
        # The row names this session's work. The root guard is what decides, so
        # the link is resolved against the anchor rather than the announcing
        # tool's cwd.
        self.beacon.write_state("anchor.cwd", "/tmp/proj")
        self._observe(cwd="/tmp/elsewhere", title=self.TITLE)
        self.assertEqual(self._link(), ("", ""))
        self.assertEqual(self._refs(), [])

    def test_an_unanchored_session_publishes_nothing(self):
        # SessionStart anchors every session, so this is the pane that has not
        # had one yet — it gets the link on the next publish like anything else.
        self._observe(title=self.TITLE)
        self.assertEqual(self._link(), ("", ""))

    def test_a_produced_artifact_does_not_move_the_link(self):
        # The link is what the session is about; a merge, an issue, or a release
        # goes on the row without claiming that slot.
        self.beacon.write_state("anchor.cwd", "/tmp/proj")
        self._observe(key="issue.created", uri="https://github.com/o/r/issues/12")
        self.assertEqual(self._link(), ("", ""))
        self.assertEqual(self._refs(), ["#12"])


class AnnouncedCrUnderAWorkspace(BeaconTest):
    """PROV-07 tier 0 for a session started from a folder of checkouts.

    Such a session's anchor is in no project, so it has no link of its own: a
    CR it opened in a checkout below it is the work it is about. Real
    directories under a fake $HOME, because the rule turns on whether the
    anchor holds a project marker."""

    URL = "https://gitlab.example.com/g/container/-/merge_requests/55"
    TITLE = "Build the 11.0 image"

    def setUp(self):
        super().setUp()
        self._home = tempfile.TemporaryDirectory()
        self.addCleanup(self._home.cleanup)
        home = Path(self._home.name).resolve()
        patcher = mock.patch.dict(os.environ, {"HOME": str(home)})
        patcher.start()
        self.addCleanup(patcher.stop)
        self.workspace = home / "src" / "acme"
        self.checkout = self._project(self.workspace / "container")
        self.sibling = self._project(self.workspace / "docs")
        self.outside = self._project(home / "elsewhere")

    @staticmethod
    def _project(path):
        (path / ".git").mkdir(parents=True)
        return path

    def _announce(self, anchor, cwd):
        self.beacon.write_state("anchor.cwd", str(anchor))
        line = "codes.bridgeai.anchor/cr.created " + json.dumps(
            {"uri": self.URL, "title": self.TITLE})
        with mock.patch.object(self.beacon, "_tack_landed_urls", return_value=set()):
            self.beacon._read_announcements(
                {"cwd": str(cwd), "tool_response": {"stdout": line}})

    def _link(self):
        return (self.beacon.read_state("resolved.url") or "",
                self.beacon.read_state("resolved.url_label") or "")

    def _refs(self):
        return [e["ref"] for e in self.beacon.read_state_json("deliverables", [])]

    def test_a_cr_opened_in_a_checkout_below_reaches_the_panel(self):
        self._announce(self.workspace, self.checkout)
        self.assertEqual(self._link(), (self.URL, self.TITLE))
        self.assertEqual(self._refs(), ["!55"])

    def test_the_per_turn_resolve_answers_the_same(self):
        self._announce(self.workspace, self.checkout)
        self.assertEqual(self.beacon._announced_cr_url(self.workspace),
                         (self.URL, self.TITLE))

    def test_from_a_subdirectory_of_the_checkout_too(self):
        nested = self.checkout / "deploy"
        nested.mkdir()
        self._announce(self.workspace, nested)
        self.assertEqual(self._refs(), ["!55"])

    def test_a_checkout_outside_the_workspace_does_not(self):
        self._announce(self.workspace, self.outside)
        self.assertEqual(self._link(), ("", ""))
        self.assertEqual(self._refs(), [])

    def test_an_anchor_inside_a_project_keeps_the_strict_match(self):
        # The agent wandered from the anchored checkout into a sibling: that
        # CR is not what the anchored project's link names.
        self._announce(self.checkout, self.sibling)
        self.assertEqual(self._link(), ("", ""))
        self.assertEqual(self._refs(), [])


class AnnouncedTackRoute(BeaconTest):
    """WIP-02: the route a session is on is what tack announced when it bound
    the session — the join beacon used to reconstruct by scanning route files
    for the session id, then guessing from a pin file, a branch, or a project
    name.

    The announcement carries identity only. Everything the sessions view renders
    about a tack is mutable after the binding fires, so it is asked for, not
    carried.
    """

    SID = "sid-abc"

    def setUp(self):
        super().setUp()
        # Both halves of the id the guard compares against, so a real
        # CLAUDE_CODE_SESSION_ID in the developer's own shell cannot decide
        # whether a synthetic announcement belongs to this session.
        self.beacon.write_state("claude_session_id", self.SID)
        pinned = mock.patch.dict(os.environ, {"CLAUDE_CODE_SESSION_ID": self.SID})
        pinned.start()
        self.addCleanup(pinned.stop)

    def _line(self, key, **body):
        return f"codes.bridgeai.tack/{key} " + json.dumps(body)

    def _observe(self, *lines, cwd="/tmp/proj"):
        with mock.patch.object(self.beacon, "find_project_root",
                               side_effect=lambda p: Path(str(p))), \
             mock.patch.object(self.beacon, "_tack_landed_urls", return_value=set()):
            self.beacon._read_announcements(
                {"cwd": cwd, "tool_response": {"stdout": "\n".join(lines)}})

    def _record(self):
        return self.beacon._bound_route_record()

    def _refs(self):
        return [e["ref"] for e in self.beacon.read_state_json("deliverables", [])]

    # --- the binding ---------------------------------------------------------

    def test_a_binding_records_the_route(self):
        self._observe(self._line("session.started", session=self.SID, route="cart"))
        self.assertEqual(self._record(), {"session": self.SID, "route": "cart"})

    def test_a_binding_naming_a_tack_records_it(self):
        self._observe(self._line("session.started", session=self.SID,
                                 route="cart", tack="t4"))
        self.assertEqual(self._record(),
                         {"session": self.SID, "route": "cart", "tacks": ["t4"]})

    def test_a_route_level_binding_records_no_tack(self):
        # The prompt hook binds the route before the work has a tack.
        self._observe(self._line("session.started", session=self.SID, route="cart"))
        self.assertEqual(self._record().get("tacks"), None)

    def test_a_payload_naming_no_session_is_taken_as_ours(self):
        # The id is the field a subscriber checks; its absence is a publisher
        # with nothing to disambiguate.
        self._observe(self._line("session.started", route="cart"))
        self.assertEqual(self._record().get("route"), "cart")

    def test_a_binding_for_another_session_is_ignored(self):
        # `tack session <slug> <id>` binds a session by name, so an announcement
        # can be about someone else's. Repinning this pane onto it would put
        # another session's work on this row.
        self._observe(self._line("session.started", session="someone-else",
                                 route="theirs"))
        self.assertEqual(self._record(), {})

    def test_a_binding_for_this_session_is_kept(self):
        self._observe(self._line("session.started", session=self.SID, route="cart"))
        self.assertEqual(self._record().get("route"), "cart")

    def test_a_body_with_no_route_records_nothing(self):
        self._observe(self._line("session.started", session=self.SID))
        self.assertEqual(self._record(), {})

    # --- the session stamp ---------------------------------------------------

    def test_the_record_names_the_session_it_was_announced_for(self):
        self._observe(self._line("session.started", session=self.SID, route="cart"))
        self.assertEqual(self._record()["session"], self.SID)

    def test_a_reused_pane_does_not_inherit_the_last_tenant_s_route(self):
        # State keys on the pane, which outlives any single Claude session.
        self._observe(self._line("session.started", session=self.SID, route="cart"))
        self.beacon.write_state("claude_session_id", "a-later-session")
        with mock.patch.dict(os.environ,
                             {"CLAUDE_CODE_SESSION_ID": "a-later-session"}):
            self.assertEqual(self._record(), {})

    def test_a_session_that_kept_its_id_keeps_its_route(self):
        # tack announces a binding once per session id, so wiping at the
        # boundary would strand this case with no route and nothing left to
        # re-announce one. The stamp still matches, so the record stands.
        self._observe(self._line("session.started", session=self.SID, route="cart"))
        self.beacon._wipe_session_for_fresh_start()
        self.beacon.write_state("claude_session_id", self.SID)
        self.assertEqual(self._record()["route"], "cart")

    # --- the close -----------------------------------------------------------

    def test_the_close_records_the_tacks_the_session_drove(self):
        self._observe(self._line("session.started", session=self.SID,
                                 route="cart", tack="t4"))
        self._observe(self._line("session.ended", session=self.SID, route="cart",
                                 tacks=["t4", "t5"], deliverables=[]))
        record = self._record()
        self.assertEqual(record["tacks"], ["t4", "t5"])
        self.assertTrue(record["ended"])

    def test_the_close_puts_its_deliverables_on_the_row(self):
        self._observe(self._line(
            "session.ended", session=self.SID, route="cart", tacks=["t4"],
            deliverables=["https://github.com/o/r/pull/88"]))
        self.assertEqual(self._refs(), ["#88"])

    def test_the_close_keeps_the_route(self):
        # It reports the work closing out, not the conversation ending, so the
        # row keeps naming what the session shipped.
        self._observe(self._line("session.started", session=self.SID, route="cart"))
        self._observe(self._line("session.ended", session=self.SID, route="cart",
                                 tacks=[], deliverables=[]))
        self.assertEqual(self._record()["route"], "cart")

    # --- near misses ---------------------------------------------------------

    def test_a_key_beacon_does_not_subscribe_to_is_ignored(self):
        self._observe('codes.bridgeai.tack/session.startedagain {"route":"x"}')
        self.assertEqual(self._record(), {})

    def test_another_publisher_s_session_key_is_ignored(self):
        self._observe('codes.bridgeai.other/session.started {"route":"x"}')
        self.assertEqual(self._record(), {})

    def test_a_body_that_will_not_parse_is_skipped(self):
        self._observe("codes.bridgeai.tack/session.started {not json")
        self.assertEqual(self._record(), {})

    def test_control_characters_are_stripped_from_the_slug(self):
        # The slug reaches a subprocess argv and the sessions view.
        self._observe(self._line("session.started", session=self.SID,
                                 route="cart\x1b]8;;evil\x07"))
        self.assertNotIn("\x1b", self._record()["route"])

    def test_both_publishers_in_one_output_are_read(self):
        self._observe(
            self._line("session.started", session=self.SID, route="cart"),
            'codes.bridgeai.anchor/cr.merged {"uri":"https://github.com/o/r/pull/88"}')
        self.assertEqual(self._record()["route"], "cart")
        self.assertEqual(self._refs(), ["#88"])

    # --- what it feeds -------------------------------------------------------

    def test_the_recorded_route_is_what_the_cli_is_asked_for(self):
        self._observe(self._line("session.started", session=self.SID, route="cart"))
        asked = []

        def fake_run(cmd, *a, **k):
            asked.append(cmd)
            return subprocess.CompletedProcess(
                cmd, 0, stdout=json.dumps({"slug": "cart", "tacks": []}), stderr="")

        with mock.patch.object(self.beacon, "_which", return_value="/bin/tack"), \
             mock.patch.dict(self.beacon._ROUTE_DOCS, {}, clear=True), \
             mock.patch("subprocess.run", side_effect=fake_run):
            self.beacon._route_doc()
        self.assertEqual(asked, [["tack", "tree", "cart", "--json"]])


class InstallFreshness(unittest.TestCase):
    """HOOK-14: Claude Code updates the plugin in the background, so the new
    code lands with no action from the user while the wrapper on $PATH, the
    `.zshrc` source line, and the profiles' status-bar buttons all keep the
    path they baked at install time. Reaping the old version turns that from
    stale into dead.

    The check compares paths, not versions. `beacon --version` cannot see
    either failure: the hook environment sets `CLAUDE_PLUGIN_ROOT` and the
    script prefers it over its own location, so a stale wrapper reads the
    current manifest and reports the version it is being compared against; and
    a reaped root prints no version at all, leaving nothing to compare."""

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.beacon = _load_beacon(Path(tmp.name))
        _no_iterm_prefs(self, self.beacon)

        home = tempfile.TemporaryDirectory()
        self.addCleanup(home.cleanup)
        self.home = Path(home.name)
        patcher = mock.patch("pathlib.Path.home", return_value=self.home)
        patcher.start()
        self.addCleanup(patcher.stop)

        roots = tempfile.TemporaryDirectory()
        self.addCleanup(roots.cleanup)
        self.roots = Path(roots.name)

        self.this_root = self.beacon.PLUGIN_ROOT
        self.profiles = (self.home / "Library" / "Application Support"
                         / "iTerm2" / "DynamicProfiles")

        # The suite loads beacon from this checkout, which is an inline root;
        # the drift these cases describe is a marketplace session's.
        self.inline_patcher = mock.patch.object(self.beacon, "_loaded_inline",
                                                return_value=False)
        self.inline = self.inline_patcher.start()
        self.addCleanup(self.inline_patcher.stop)

    def _make_root(self, name, *, version="1.0.0", git=False):
        """A plugin root laid out the way a marketplace cache entry is."""
        root = self.roots / name
        (root / "scripts").mkdir(parents=True)
        (root / "scripts" / "beacon").write_text("#!/usr/bin/env python3\n")
        (root / "shell").mkdir()
        (root / "shell" / "beacon.zsh").write_text("# snippet\n")
        (root / ".claude-plugin").mkdir()
        (root / ".claude-plugin" / "plugin.json").write_text(
            json.dumps({"name": "beacon", "version": version}))
        if git:
            (root / ".git").mkdir()
        return root

    def _install_wrapper(self, root):
        target = self.home / ".local" / "bin" / "beacon"
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text('#!/usr/bin/env bash\n'
                          f'exec python3 "{root / "scripts" / "beacon"}" "$@"\n')

    def _install_rc_line(self, root):
        # The sentinel carries a `·` and `_pinned_surfaces` reads the file as
        # UTF-8, so the write pins UTF-8 too: the locale default is cp1252 on
        # Windows, which encodes that character as a byte the read rejects.
        (self.home / ".zshrc").write_text(
            f'source "{root / "shell" / "beacon.zsh"}"  '
            f'{self.beacon._SHELL_SENTINEL}\n',
            encoding="utf-8")

    def _message(self):
        gone, stale = self.beacon._freshness_drift()
        if not gone and not stale:
            return ""
        return self.beacon._freshness_message(gone, stale)

    def test_nothing_installed_says_nothing(self):
        # Absent is not stale: beacon without the shell integration, or off
        # iTerm2, must not be nagged about either.
        self.assertEqual(self._message(), "")

    def test_surfaces_pointing_at_this_install_say_nothing(self):
        self._install_wrapper(self.this_root)
        self._install_rc_line(self.this_root)
        ok, msg = self.beacon.install_dynamic_profile()
        self.assertTrue(ok, msg)
        self.assertEqual(self._message(), "")

    def test_an_older_root_that_still_exists_is_reported_as_stale(self):
        old = self._make_root("2.11.0")
        self._install_wrapper(old)
        self._install_rc_line(old)

        message = self._message()
        self.assertIn("still there, so these run its older code", message)
        self.assertIn(str(old / "scripts" / "beacon"), message)
        self.assertIn("the `beacon` command on $PATH", message)
        self.assertIn("the .zshrc shell integration", message)
        # One `install` writes every surface from one root, so they drift
        # together — the path is named once, not once per surface.
        self.assertEqual(message.count(str(old / "scripts" / "beacon")), 1)

    def test_a_reaped_root_is_reported_as_gone(self):
        # The case the version comparison went quietest on, because a wrapper
        # whose target is gone prints no version to compare.
        reaped = self.roots / "2.9.0"
        self._install_wrapper(reaped)
        self._install_rc_line(reaped)

        message = self._message()
        self.assertIn("gone, so these do nothing at all", message)
        self.assertIn(str(reaped / "scripts" / "beacon"), message)
        self.assertNotIn("still there", message)

    def test_a_matching_version_at_another_path_is_still_drift(self):
        # The regression that made the old check blind: the hook environment
        # sets CLAUDE_PLUGIN_ROOT and the script prefers it over its own
        # location, so the stale wrapper reported the *current* manifest's
        # version and the two sides came out equal at every amount of drift.
        same_version = self._make_root("twin", version=self.beacon._plugin_version())
        self._install_wrapper(same_version)

        self.assertIn(str(same_version / "scripts" / "beacon"), self._message())

    def test_a_git_checkout_is_how_beacon_is_developed_and_stays_silent(self):
        self._install_wrapper(self._make_root("checkout", git=True))
        self.assertEqual(self._message(), "")

    def test_a_deleted_git_checkout_is_still_gone(self):
        # The dev exemption covers a checkout that is there, not the absence
        # of one — nothing runs either way.
        checkout = self._make_root("checkout", git=True)
        self._install_wrapper(checkout)
        shutil.rmtree(checkout)
        self.assertIn("gone, so these do nothing at all", self._message())

    def test_an_inline_session_leaves_the_marketplace_install_alone(self):
        # `claude --plugin-dir <checkout>` loads the working copy for one
        # session; surfaces still reaching the cached install are what every
        # other session runs, not an update left behind.
        self.inline.return_value = True
        marketplace = self._make_root("2.20.1")
        self._install_wrapper(marketplace)
        self._install_rc_line(marketplace)
        self.assertEqual(self._message(), "")

    def test_an_inline_session_still_reports_a_gone_root(self):
        self.inline.return_value = True
        self._install_wrapper(self.roots / "2.9.0")
        self.assertIn("gone, so these do nothing at all", self._message())

    def test_a_root_outside_the_plugin_cache_was_loaded_inline(self):
        self.inline_patcher.stop()
        # Under a relocated config dir, not the home directory: CLAUDE_CONFIG_DIR
        # moves the cache, and the cache is still the cache.
        cache_root = self.roots / "config" / "plugins" / "cache" / "mkt" / "beacon" / "2.20.1"
        cache_root.mkdir(parents=True)
        with mock.patch.object(self.beacon, "PLUGIN_ROOT", cache_root):
            self.assertFalse(self.beacon._loaded_inline())
        with mock.patch.object(self.beacon, "PLUGIN_ROOT", self.roots / "checkout"):
            self.assertTrue(self.beacon._loaded_inline())
        self.inline_patcher.start()

    def test_the_advice_names_the_slash_command_and_the_new_root(self):
        self._install_wrapper(self._make_root("2.11.0"))
        message = self._message()
        self.assertIn("/beacon:install-beacon", message)
        self.assertIn(str(self.this_root), message)
        # Naming the shell's own `install` here is the one wrong answer: run
        # through the stale wrapper it re-points every surface at the path it
        # already names.
        self.assertIn("cannot fix it", message)

    def test_the_subcommand_prints_the_sessionstart_context_envelope(self):
        self._install_wrapper(self._make_root("2.11.0"))
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            self.beacon.cmd_freshness(types.SimpleNamespace())
        payload = json.loads(out.getvalue())["hookSpecificOutput"]
        self.assertEqual(payload["hookEventName"], "SessionStart")
        self.assertIn("/beacon:install-beacon", payload["additionalContext"])

    def test_the_finding_goes_out_on_the_channel_the_user_sees(self):
        """`additionalContext` reaches the model, which is free to answer the
        prompt in front of it and never mention what it read. `systemMessage`
        is the one hook output Claude Code renders to the user, so the finding
        is not delivered unless it goes there too."""
        self._install_wrapper(self._make_root("2.11.0"))
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            self.beacon.cmd_freshness(types.SimpleNamespace())
        banner = json.loads(out.getvalue())["systemMessage"]
        self.assertIn("/beacon:install-beacon", banner)
        self.assertIn("cli is outdated", banner)
        # One line: it is rendered as a banner, not a report.
        self.assertNotIn("\n", banner)
        # `<source>: <resolution>  # <reasoning>`. These stack one per plugin,
        # so the command to type sits where the eye lands rather than at the
        # end of a sentence.
        self.assertEqual(banner, "beacon: /beacon:install-beacon  # cli is outdated")

    def test_the_context_does_not_ask_to_be_relayed(self):
        """The plea it opened with was not a mechanism — it asked the model to
        do what `systemMessage` now does, and a model answering the question in
        front of it skipped it. Naming both channels one instruction is how the
        two drift apart again."""
        self._install_wrapper(self._make_root("2.11.0"))
        message = self._message()
        self.assertNotIn("PLEASE TELL THE USER", message)
        self.assertNotIn("do not skip", message)

    def test_the_banner_reads_the_same_whatever_drifted(self):
        """One command repairs every entry point, so which of them are behind,
        and how many, changes nothing the reader would do about it — and that
        reader need not know beacon installs a CLI at all. The breakdown keeps
        the two readers who ask for it: the context and `doctor`."""
        root = self._make_root("2.11.0")
        self._install_rc_line(root)                           # stale
        self._install_wrapper(self.roots / "2.9.0")           # reaped
        gone, stale = self.beacon._freshness_drift()
        banner = self.beacon._FRESHNESS_BANNER
        self.assertIn("cli is outdated", banner)
        self.assertIn("/beacon:install-beacon", banner)
        for absent in ("entry point", ".zshrc", "$PATH", "iTerm2", "gone"):
            self.assertNotIn(absent, banner)
        summary = self.beacon._freshness_summary(gone, stale)
        self.assertIn("the .zshrc line runs an older install", summary)
        self.assertIn("the $PATH command reaches a plugin root that is gone",
                      summary)

    def test_a_clean_install_prints_no_envelope_at_all(self):
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            self.beacon.cmd_freshness(types.SimpleNamespace())
        self.assertEqual(out.getvalue(), "")


class InactiveLook(BeaconTest):
    """STATE-16: a pause the idle sweep set is still `pause`, drawn as
    `inactive` everywhere a mode shows, so it never passes for one the user
    declared."""

    def test_the_sweeps_pause_draws_inactive_and_the_users_draws_paused(self):
        spec = self.beacon._mode_spec
        self.assertEqual(spec("pause")["label"], "paused")
        swept = spec("pause", self.beacon.PARKED_BY)
        self.assertEqual((swept["glyph"], swept["label"]), ("💤", "inactive"))
        self.assertNotEqual(swept["band"], spec("pause")["band"])
        self.assertTrue(swept["stood_down"], "the look changes, not the behavior")
        self.assertEqual(spec("release", self.beacon.PARKED_BY), spec("release"))

    def test_the_panel_ribbon_says_inactive_once(self):
        self.beacon.write_mode("pause", "inactive for >1 hr", by=self.beacon.PARKED_BY)
        mode = self.beacon._status_panel_mode()
        self.assertEqual((mode["glyph"], mode["label"], mode["note"]), ("💤", "inactive", "for >1 hr"))
        self.beacon.write_mode("pause", "back after lunch")
        mode = self.beacon._status_panel_mode()
        self.assertEqual((mode["glyph"], mode["label"], mode["note"]), ("⏸", "paused", "back after lunch"))

    def test_the_sessions_view_and_json_carry_it(self):
        self.beacon.write_mode("pause", "inactive for >30 min", by=self.beacon.PARKED_BY)
        self.beacon.write_state("anchor.project", "acme/widget")
        self.beacon.write_state("anchor.cwd", str(self.data_dir))
        record = self.beacon._resolve_session(self.beacon.session_hash())
        self.assertEqual((record["mode"]["glyph"], record["mode"]["inactive"]), ("💤", True))


class AutoPauseWithNoServe(BeaconTest):
    """STATE-17: auto-pause parks nothing unless `beacon serve` runs, so a
    session start and `doctor` both say so when it's on and nothing answers."""

    def _envelope(self, window, answering):
        with mock.patch.object(self.beacon, "_load_config", return_value={"auto_pause": window} if window else {}), \
             mock.patch.object(self.beacon, "_freshness_drift", return_value=({}, {})), \
             mock.patch.object(self.beacon, "_serve_answering", return_value=answering):
            out = io.StringIO()
            with contextlib.redirect_stdout(out):
                self.beacon.cmd_freshness(types.SimpleNamespace())
        return json.loads(out.getvalue()) if out.getvalue() else None

    def test_on_with_nothing_answering_names_the_remedy(self):
        env = self._envelope("30m", answering=False)
        self.assertEqual(env["systemMessage"],
                         "beacon: beacon serve install  # auto-pause is on, but nothing is running it")
        self.assertIn("auto-pause off", env["hookSpecificOutput"]["additionalContext"])

    def test_off_or_served_says_nothing(self):
        self.assertIsNone(self._envelope(None, answering=False))
        self.assertIsNone(self._envelope("off", answering=False))
        self.assertIsNone(self._envelope("30m", answering=True))

    def test_it_shares_the_envelope_with_install_drift(self):
        with mock.patch.object(self.beacon, "_load_config", return_value={"auto_pause": "1h"}), \
             mock.patch.object(self.beacon, "_freshness_drift",
                               return_value=({Path("/gone/scripts/beacon"): [("the `beacon` command on $PATH", "the $PATH command")]}, {})), \
             mock.patch.object(self.beacon, "_serve_answering", return_value=False):
            out = io.StringIO()
            with contextlib.redirect_stdout(out):
                self.beacon.cmd_freshness(types.SimpleNamespace())
        banner = json.loads(out.getvalue())["systemMessage"].splitlines()
        self.assertEqual(banner, [self.beacon._FRESHNESS_BANNER, self.beacon._AUTO_PAUSE_BANNER])

    def test_doctor_reports_whether_anything_runs_it(self):
        for answering, status in ((False, self.beacon._DOCTOR_WARN), (True, self.beacon._DOCTOR_OK)):
            with self.subTest(answering=answering), \
                    mock.patch.object(self.beacon, "_load_config", return_value={"auto_pause": "30m"}), \
                    mock.patch.object(self.beacon, "_serve_answering", return_value=answering), \
                    mock.patch.object(self.beacon, "_is_iterm_installed", return_value=False):
                row = [c for c in self.beacon._doctor_checks() if c["name"] == "auto-pause"]
                self.assertEqual([c["status"] for c in row], [status])
        with mock.patch.object(self.beacon, "_load_config", return_value={}), \
                mock.patch.object(self.beacon, "_is_iterm_installed", return_value=False):
            self.assertEqual([c for c in self.beacon._doctor_checks() if c["name"] == "auto-pause"], [])


class ResetLayoutToStock(unittest.TestCase):
    """CLI-20: clearing the app-wide prefs beacon's surfaces render through, so
    a machine reads the way a first install does.

    A recommendation cannot be audited for gaps from a machine already holding
    the gaps shut — which is the whole reason this exists. What keeps it from
    being a bad trade is the bound: it clears render inputs, never the user's
    own profiles, bindings, presets or arrangements."""

    # Keys that are the user's configuration rather than a beacon render input.
    # Clearing any of these loses work the backup is the only route back from,
    # so the family list is asserted against them rather than reviewed by eye.
    # Spelled as iTerm2 spells them: several carry spaces ("New Bookmarks",
    # not "NewBookmarks"), and a guard written in the wrong spelling passes
    # against a key that does not exist, which is no guard at all.
    OFF_LIMITS = {
        "New Bookmarks", "Default Bookmark Guid",     # every saved profile
        "GlobalKeyMap", "Actions", "PointerActions",  # key + mouse bindings
        "Custom Color Presets", "Window Arrangements", "Default Arrangement Name",
        "Workgroups", "ToolbeltTools", "Coprocess MRU", "findMode",
        "HotkeyMigratedFromSingleToMulti", "Secure Input",
    }

    def setUp(self):
        self.iterm = _load_beacon_iterm()

    def _args(self, **kw):
        return types.SimpleNamespace(**{"write": True, "yes": True, **kw})

    def _keys(self):
        return [k for f in self.iterm.RESET_FAMILIES for k in f["keys"]]

    @staticmethod
    def _fake_run(calls, running, set_keys):
        """`subprocess.run` answering the running-check, reporting `set_keys` as
        the only ones with a value, and succeeding at everything else."""
        def run(cmd, *a, **k):
            calls.append(cmd)
            out = ""
            if cmd[:1] == ["osascript"] and "is running" in cmd[-1]:
                out = "true" if running else "false"
            elif cmd[:2] == ["defaults", "read"]:
                if cmd[3] not in set_keys:
                    return subprocess.CompletedProcess(cmd, 1, stdout="", stderr="")
                out = "1"
            return subprocess.CompletedProcess(cmd, 0, stdout=out, stderr="")
        return run

    def test_no_family_names_a_key_that_is_the_users_own(self):
        self.assertEqual(self.OFF_LIMITS.intersection(self._keys()), set())

    def test_every_key_is_listed_once(self):
        keys = self._keys()
        self.assertEqual(sorted(keys), sorted(set(keys)))

    def test_the_layout_beacon_recommends_is_inside_what_reset_clears(self):
        # Anything `configure` writes has to be something `reset` can take back
        # out, or a reset leaves the machine holding beacon's own settings and
        # reports a clean baseline it does not have.
        # The keymap row only removes beacon's own entry from the user's
        # GlobalKeyMap, which reset deliberately leaves alone.
        recommended = {s["key"] for s in self.iterm.RECOMMENDED_LAYOUT if s["type"] != "keymap"}
        self.assertTrue(recommended.issubset(set(self._keys())),
                        recommended - set(self._keys()))

    def test_only_keys_with_a_value_are_cleared(self):
        calls = []
        set_keys = {"TabViewType", "HTMLTabTitles"}
        with mock.patch("subprocess.run",
                        side_effect=self._fake_run(calls, False, set_keys)), \
                contextlib.redirect_stdout(io.StringIO()):
            self.iterm.cmd_reset_layout(self._args())
        deleted = {c[3] for c in calls if c[:2] == ["defaults", "delete"]}
        self.assertEqual(deleted, set_keys)

    def test_the_domain_is_exported_before_anything_is_deleted(self):
        calls = []
        with mock.patch("subprocess.run",
                        side_effect=self._fake_run(calls, False, {"TabViewType"})), \
                contextlib.redirect_stdout(io.StringIO()):
            self.iterm.cmd_reset_layout(self._args())
        verbs = [c[1] for c in calls if c[:1] == ["defaults"]]
        self.assertIn("export", verbs)
        self.assertIn("delete", verbs)
        self.assertLess(verbs.index("export"), verbs.index("delete"),
                        "the backup has to land before the first delete")

    def test_a_running_iterm_defers_instead_of_deleting_in_process(self):
        # Same trap as `configure --write`: iTerm2 rewrites the plist from
        # memory on quit, so a delete now is undone — and the backup taken now
        # would miss whatever it still holds.
        calls = []
        with mock.patch("subprocess.run",
                        side_effect=self._fake_run(calls, True, {"TabViewType"})), \
                mock.patch.object(self.iterm, "_run_after_quit") as deferred, \
                contextlib.redirect_stdout(io.StringIO()):
            self.iterm.cmd_reset_layout(self._args())
        self.assertFalse([c for c in calls if c[:2] == ["defaults", "delete"]],
                         "deleted while iTerm2 was up")
        self.assertFalse([c for c in calls if c[:2] == ["defaults", "export"]],
                         "backed up the plist iTerm2 is about to overwrite")
        deferred.assert_called_once()
        self.assertEqual(deferred.call_args[0][0],
                         ["reset-layout", "--write", "--yes"])

    def test_nothing_set_makes_the_write_a_no_op(self):
        calls = []
        out = io.StringIO()
        with mock.patch("subprocess.run",
                        side_effect=self._fake_run(calls, False, set())), \
                contextlib.redirect_stdout(out):
            self.iterm.cmd_reset_layout(self._args())
        self.assertNotIn("export", [c[1] for c in calls if c[:1] == ["defaults"]])
        self.assertIn("already at iTerm2's default", out.getvalue())

    def test_a_multiline_array_value_stays_on_its_row(self):
        value = '(\n    "",\n    "/a/very/long/path/that/keeps/going/and/going.png"\n)'
        shown = self.iterm._one_line(value)
        self.assertNotIn("\n", shown)
        self.assertLessEqual(len(shown), 60)

    def test_an_empty_value_reads_as_empty_not_as_missing(self):
        self.assertEqual(self.iterm._one_line(""), "(empty)")

    def test_the_audit_exits_non_zero_while_anything_is_set(self):
        calls = []
        with mock.patch("subprocess.run",
                        side_effect=self._fake_run(calls, False, {"TabViewType"})), \
                contextlib.redirect_stdout(io.StringIO()):
            with self.assertRaises(SystemExit) as raised:
                self.iterm.cmd_reset_layout(self._args(write=False))
        self.assertEqual(raised.exception.code, 1)
        self.assertFalse([c for c in calls if c[:2] == ["defaults", "delete"]],
                         "the audit is read-only")

    def test_the_audit_names_the_flag_that_clears(self):
        calls = []
        out = io.StringIO()
        with mock.patch("subprocess.run",
                        side_effect=self._fake_run(calls, False, {"TabViewType"})), \
                contextlib.redirect_stdout(out):
            with self.assertRaises(SystemExit):
                self.iterm.cmd_reset_layout(self._args(write=False))
        self.assertIn("--write", out.getvalue())


@unittest.skipIf(sys.platform == "win32", "terminal devices are POSIX-only")
class IdleSweep(BeaconTest):
    """STATE-16 / WIP-21: `serve`'s idle sweep parks a dev-cycle session that
    has sat idle or waiting past the auto-pause window, rendering it to its own
    pane through the terminal it recorded at SessionStart (HOOK-15)."""

    HASH = "a1b2c3d4e5f60718"
    GUID = "PANE-GUID-1"
    NOON = datetime(2026, 10, 1, 12, 0).timestamp()

    def setUp(self):
        super().setUp()
        master, slave = os.openpty()
        self.addCleanup(os.close, master)
        self.addCleanup(os.close, slave)
        self.tty = os.ttyname(slave)
        self._configure("1h")

    def _configure(self, window):
        path = self.beacon._config_file()
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps({"auto_pause": window}))

    def _session(self, sh=HASH, age=2 * 3600, now=None, **fields):
        state = {"activity": "blocked", "tty": self.tty,
                 "iterm_session_id": self.GUID, **fields}
        self.beacon.STATE_DIR.mkdir(parents=True, exist_ok=True)
        stamp = (time.time() if now is None else now) - age
        for field, value in state.items():
            if value is None:
                continue
            p = self.beacon.STATE_DIR / f"{sh}.{field}"
            p.write_text(value)
            os.utime(p, (stamp, stamp))

    def _read(self, field, sh=HASH):
        return self.beacon._read_state_for(sh, field)

    def _mode(self, sh=HASH):
        raw = self._read("mode", sh)
        return json.loads(raw) if raw else None

    def test_parks_a_waiting_session_past_the_window(self):
        self._session(now=self.NOON, **{"pending-attention": "1"})
        self.assertEqual(self.beacon.idle_sweep(now=self.NOON), [self.HASH])
        mode = self._mode()
        self.assertEqual((mode["name"], mode["by"]), ("pause", "sweep"))
        self.assertEqual(mode["note"], "inactive for >1 hr")
        self.assertIsNone(self._read("pending-attention"))
        self.assertEqual(self._read("activity"), "idle")

    def test_renders_to_the_recorded_pane(self):
        seen = []
        self.beacon._cli.side_effect = lambda *a, **k: seen.append(
            (a, self.beacon.session_hash(), self.beacon._PANE.tty))
        self._session()
        self.beacon.idle_sweep()
        # A park the sweep made leads the tab with the inactive look's glyph, not the user's ⏸ (STATE-16).
        self.assertIn((("uservar", "beacon_title_prefix", "💤 "), self.HASH, self.tty), seen)
        self.assertIn((("set-name", self.GUID, self.beacon.TITLE_FORMAT),
                       self.HASH, self.tty), seen)
        self.assertTrue((self.beacon.CACHE_DIR / f"engaged-{self.GUID}").exists())
        self.assertIsNone(self.beacon._PANE.hash, "the render target outlives the park")

    def test_leaves_alone_what_state_16_excludes(self):
        cases = {
            "working": {"activity": "working"},
            "declared mode": {"mode": json.dumps({"name": "release", "note": ""})},
            "declared pause": {"mode": json.dumps({"name": "pause", "note": "lunch"})},
            "no terminal": {"tty": None},
            "terminal gone": {"tty": "/dev/ttys-gone"},
            "not a terminal": {"tty": str(self.beacon.CACHE_DIR)},
            "no pane handle": {"iterm_session_id": None},
        }
        for i, (name, fields) in enumerate(cases.items()):
            sh = f"{i:016x}"
            self._session(sh=sh, **fields)
            before = {p.name: p.read_text()
                      for p in self.beacon.STATE_DIR.glob(f"{sh}.*")}
            with self.subTest(name):
                self.assertNotIn(sh, self.beacon.idle_sweep())
                after = {p.name: p.read_text()
                         for p in self.beacon.STATE_DIR.glob(f"{sh}.*")}
                self.assertEqual(before, after, "an excluded session's state is left as it was")

    def test_line_two_says_since_when(self):
        self._session(activity="idle", now=self.NOON)
        seen = []
        self.beacon._cli.side_effect = lambda *a, **k: seen.append(a)
        self.beacon.idle_sweep(now=self.NOON)
        line2 = [a for a in seen if a[:2] == ("uservar", "beacon_task_nl")]
        self.assertTrue(line2 and line2[-1][2].strip() == "inactive for >1 hr", line2)

    def test_note_buckets_the_elapsed_time(self):
        now = datetime(2026, 10, 1, 9, 0).timestamp()
        cases = {
            31 * 60: "for >30 min",
            2 * 3600: "for >1 hr",
            86400: "since yesterday",
            3 * 86400: "for >1 day",
            8 * 86400: "for >1 week",
        }
        for ago, span in cases.items():
            with self.subTest(ago=ago):
                self.assertEqual(self.beacon._park_note(now - ago, now, 30 * 60),
                                 f"inactive {span}")

    def test_first_bucket_is_the_park_window(self):
        now = datetime(2026, 10, 1, 9, 0).timestamp()
        cases = {
            (10 * 60, 11 * 60): "for >10 min",
            (90 * 60, 91 * 60): "for >90 min",
            (2 * 3600, 2 * 3600 + 60): "for >2 hr",
            (2 * 3600, 3 * 3600): "for >2 hr",
            (45, 60): "for >45 sec",
        }
        for (window, ago), span in cases.items():
            with self.subTest(window=window, ago=ago):
                self.assertEqual(self.beacon._park_note(now - ago, now, window),
                                 f"inactive {span}")

    def test_yesterday_waits_for_the_first_hour(self):
        now = datetime(2026, 10, 1, 0, 30).timestamp()
        self.assertEqual(self.beacon._park_note(now - 40 * 60, now, 30 * 60),
                         "inactive for >30 min")
        self.assertEqual(self.beacon._park_note(now - 2 * 3600, now, 30 * 60),
                         "inactive since yesterday")

    def test_sweep_moves_a_park_to_its_next_bucket(self):
        self._session(now=self.NOON)
        self.beacon.idle_sweep(now=self.NOON)
        since = self._mode()["parked"]["since"]
        seen = []
        self.beacon._cli.side_effect = lambda *a, **k: seen.append(a)
        self.beacon.idle_sweep(now=self.NOON + 3600)
        self.assertFalse(seen, "a note still in its bucket is left alone")
        self.beacon.idle_sweep(now=self.NOON + 8 * 86400)
        mode = self._mode()
        self.assertEqual((mode["name"], mode["by"], mode["note"]),
                         ("pause", "sweep", "inactive for >1 week"))
        self.assertEqual(mode["parked"]["since"], since, "relabeling keeps the original time")
        self.assertTrue(seen, "the new note is rendered to the pane")

    def test_sweep_leaves_a_declared_pause_note_alone(self):
        self._session(mode=json.dumps({"name": "pause", "note": "lunch"}))
        self.beacon.idle_sweep(now=time.time() + 8 * 86400)
        self.assertEqual(self._mode()["note"], "lunch")

    def test_waits_for_the_window(self):
        self._session(age=30 * 60)
        self.assertEqual(self.beacon.idle_sweep(), [])

    def test_off_unless_configured(self):
        self._session()
        for window in ("off", None):
            path = self.beacon._config_file()
            path.write_text(json.dumps({} if window is None else {"auto_pause": window}))
            self.assertEqual(self.beacon.idle_sweep(), [])
        self.assertIsNone(self._mode())

    def test_one_failure_does_not_stop_the_sweep(self):
        self._session(sh="0" * 16)
        self._session(sh="f" * 16)
        real = self.beacon.render

        def flaky():
            if self.beacon.session_hash() == "0" * 16:
                raise RuntimeError("boom")
            real()

        with mock.patch.object(self.beacon, "render", side_effect=flaky):
            self.assertEqual(self.beacon.idle_sweep(), ["f" * 16])
        ops = [e["op"] for e in self.beacon.read_error_log()]
        self.assertIn("serve.park", ops)


class ParkExit(BeaconTest):
    """STATE-16: a park ends on the first hook that isn't the session asking;
    a pause the user declared keeps STATE-04's rule."""

    def _hook(self, event, payload=None):
        with mock.patch.object(sys, "stdin", io.StringIO(json.dumps(payload or {}))):
            self.beacon.cmd_hook(mock.Mock(event=event))

    def test_tool_result_ends_a_park(self):
        self.beacon.write_mode("pause", by="sweep")
        self._hook("PostToolUse")
        self.assertEqual(self.beacon.read_mode()[0], "dev")

    def test_asking_hooks_keep_a_park(self):
        for event, payload in (("Notification", {"notification_type": "idle_prompt"}),
                               ("PermissionRequest", {})):
            self.beacon.write_mode("pause", by="sweep")
            with self.subTest(event):
                self._hook(event, payload)
                self.assertEqual(self.beacon.read_mode()[0], "pause")

    def test_declared_pause_survives_tool_hooks(self):
        self.beacon.write_mode("pause", "lunch")
        self._hook("PostToolUse")
        self.assertEqual(self.beacon.read_mode(), ("pause", "lunch"))

    def test_declaring_a_pause_takes_it_from_the_sweep(self):
        self.beacon.write_mode("pause", by="sweep")
        self.beacon.cmd_pause(mock.Mock(note=["lunch"], clear_screen=False))
        self._hook("PostToolUse")
        self.assertEqual(self.beacon.read_mode(), ("pause", "lunch"))


class PaneTtyRecord(BeaconTest):
    """HOOK-15: SessionStart records the pane's terminal; disengaging drops it,
    so an ended session has no pane for the sweep to render to."""

    def _iterm(self, path):
        fake = types.SimpleNamespace(_ancestor_tty=lambda: path)
        return mock.patch.object(self.beacon, "_iterm_module", return_value=fake)

    def test_records_and_clears(self):
        with self._iterm("/dev/ttys042"):
            self.beacon._record_pane_tty()
        self.assertEqual(self.beacon.read_state("tty"), "/dev/ttys042")
        with self._iterm(None):
            self.beacon._record_pane_tty()
        self.assertIsNone(self.beacon.read_state("tty"))

    def test_disengage_drops_it(self):
        self.beacon.write_state("tty", "/dev/ttys042")
        self.beacon._disengage()
        self.assertIsNone(self.beacon.read_state("tty"))


class CliTtyRouting(unittest.TestCase):
    """CLI-21: while the sweep renders a pane, escape-writing verbs carry
    `--tty`; Apple Events verbs don't take it."""

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.beacon = _load_beacon(Path(self._tmp.name))

    def test_osc_verbs_get_the_pane_tty(self):
        runs = []

        def fake_run(cmd, *a, **k):
            runs.append(cmd)
            return subprocess.CompletedProcess(cmd, 0, stdout=b"", stderr=b"")

        self.beacon._PANE.tty = "/dev/ttys042"
        self.addCleanup(setattr, self.beacon._PANE, "tty", None)
        with mock.patch("subprocess.run", side_effect=fake_run):
            self.beacon._cli("tab-color", "abcdef")
            self.beacon._cli("set-name", "GUID", "x")
        self.assertEqual(runs[0][2:], ["tab-color", "--tty", "/dev/ttys042", "abcdef"])
        self.assertEqual(runs[1][2:], ["set-name", "GUID", "x"])


@unittest.skipIf(sys.platform == "win32", "terminal devices are POSIX-only")
class CliTtyFlag(unittest.TestCase):
    """CLI-21: `--tty` writes to the named device and refuses anything that
    isn't a character device the invoking user owns."""

    def setUp(self):
        self.iterm = _load_beacon_iterm()
        self.addCleanup(setattr, self.iterm, "_TTY", None)

    def test_writes_to_the_named_terminal(self):
        master, slave = os.openpty()
        self.addCleanup(os.close, master)
        self.addCleanup(os.close, slave)
        self.iterm.main(["tab-color", "--tty", os.ttyname(slave), "abcdef"])
        self.assertEqual(os.read(master, 256), b"\x1b]1337;SetColors=tab=abcdef\x07")

    def test_refuses_a_regular_file(self):
        with tempfile.NamedTemporaryFile() as f:
            with self.assertRaises(SystemExit) as cm:
                self.iterm.main(["tab-color", "--tty", f.name, "abcdef"])
        self.assertIn("not a terminal device", str(cm.exception))
