"""Tests for the rich tab label (`tab.rich`, TITLE-08): the opt-in path that
draws the label as iTerm2 rich tab lines instead of through the session name.

Every test here runs with `tab.rich` on; test_beacon.py covers the default,
session-name label (TITLE-05)."""

from __future__ import annotations

import contextlib
import io
import json
import os
import plistlib
import sys
import tempfile
import types
import unittest
from pathlib import Path
from unittest import mock

from test_beacon import (
    BeaconTest,
    _base_state,
    _load_beacon,
    _load_beacon_iterm,
    _no_iterm_prefs,
    _render_profile_template,
)

GUID = "6E1F1C1A-0000-4000-8000-000000000001"


def _record_cli(calls: list):
    """A stand-in for `_cli` that records each call. A `uservar-batch` (CLI-12)
    is recorded as the `uservar` calls it stands for, so an assertion about one
    slot holds however the render grouped the slots into processes."""
    def record(*args, **_kwargs):
        if args and args[0] == "uservar-batch":
            calls.extend(("uservar", *pair.split("=", 1)) for pair in args[1:])
        else:
            calls.append(args)
    return record


class RichTest(BeaconTest):
    def setUp(self):
        super().setUp()
        patcher = mock.patch.object(self.beacon, "_cli", side_effect=_record_cli(self.cli_calls))
        patcher.start()
        self.addCleanup(patcher.stop)
        rich = mock.patch.object(self.beacon, "_rich_tabs", return_value=True)
        rich.start()
        self.addCleanup(rich.stop)

    def _label(self) -> str:
        return self.beacon.read_state_json("resolved", {}).get("label", "")


class RichTabLabel(RichTest):
    """TITLE-08: the tab's rich lines interpolate user vars the render
    publishes: `beacon_label` (line 1, the lead and the project) and
    `beacon_task_line` (line 2). No session name and no profile swap: the pane
    was born in the beacon profile (CLI-18d), so the vars are the whole write."""

    def test_first_render_publishes_the_label(self):
        self.beacon.apply({**_base_state(), "activity": "idle"})
        self.assertIn(("uservar", "beacon_label", "acme/widget"), self.cli_calls)

    def test_no_render_names_the_session_or_swaps_the_profile(self):
        self.beacon.apply({**_base_state(), "activity": "idle", "mode": "pause"})
        self.assertEqual([c for c in self.cli_calls if c[0] in ("set-name", "set-profile")], [])

    def test_a_render_with_nothing_new_publishes_no_vars(self):
        self.beacon.apply({**_base_state(), "activity": "idle"})
        self.cli_calls.clear()
        self.beacon.apply({**_base_state(), "activity": "working"})
        self.assertEqual([c for c in self.cli_calls if c[0] == "uservar"], [])

    def test_the_vars_go_out_in_one_process(self):
        calls = []
        with mock.patch.object(self.beacon, "_cli", side_effect=lambda *a, **k: calls.append(a)):
            self.beacon.apply({**_base_state(), "task": "ship it"})
        self.assertEqual(len([c for c in calls if c[0] == "uservar-batch"]), 1)
        self.assertEqual([c for c in calls if c[0] == "uservar"], [])

    def test_switching_from_the_session_name_label_republishes_every_slot(self):
        # A snapshot the session-name label wrote has no `label`, so the first
        # rich render must not read its own slots as already published.
        self.beacon.write_state("resolved", json.dumps({
            "project": "acme/widget", "task": "ship it", "task_nl": "ship it",
            "profile": "beacon", "title_prefix": " "}))
        self.beacon.apply({**_base_state(), "task": "ship it"})
        published = {c[1] for c in self.cli_calls if c[0] == "uservar"}
        self.assertEqual(published, {"beacon_label", "beacon_task_line",
                                     "beacon_project", "beacon_task"})

    def test_switching_back_restores_the_session_name_label(self):
        self.beacon.apply({**_base_state(), "task": "ship it"})
        self.cli_calls.clear()
        with mock.patch.object(self.beacon, "_rich_tabs", return_value=False), \
                mock.patch.dict(os.environ, {"ITERM_SESSION_ID": f"w0t0p0:{GUID}"}):
            self.beacon.apply({**_base_state(), "task": "ship it"})
        self.assertIn(("set-profile", "beacon"), self.cli_calls)
        self.assertIn(("set-name", f"w0t0p0:{GUID}", self.beacon.TITLE_FORMAT), self.cli_calls)

    def test_disengaging_unsets_the_label_so_the_shell_label_returns(self):
        self.beacon.apply({**_base_state(), "activity": "idle"})
        self.cli_calls.clear()
        self.beacon._disengage()
        self.assertIn(("uservar", "beacon_label"), self.cli_calls)
        self.assertNotIn(("uservar", "beacon_label", ""), self.cli_calls)
        self.assertNotIn("set-name", [c[0] for c in self.cli_calls])

    def test_the_first_turn_sets_no_session_name(self):
        self.beacon.write_state("iterm_session_id", GUID)
        args = mock.Mock(event="UserPromptSubmit")
        with mock.patch.object(sys, "stdin", io.StringIO(json.dumps({"prompt": "hi"}))):
            self.beacon.cmd_hook(args)
        self.assertNotIn("set-name", [c[0] for c in self.cli_calls])


class RichProfile(unittest.TestCase):
    """TITLE-08: the template declares the rich lines, and `tab.rich` cascades
    to iTerm2's own `Show Rich Tab Content` switch when the profile is written."""

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.home = Path(tmp.name)
        self.beacon = _load_beacon(self.home / "data")
        home = mock.patch("pathlib.Path.home", return_value=self.home)
        home.start()
        self.addCleanup(home.stop)

    def _write(self, rich: bool, prefs: dict | None = None) -> dict:
        with mock.patch.object(self.beacon, "_rich_tabs", return_value=rich), \
                mock.patch.object(self.beacon, "_iterm_prefs", return_value=prefs or {}):
            ok, msg = self.beacon.install_dynamic_profile()
        self.assertTrue(ok, msg)
        written = self.beacon._iterm_profiles_dir() / "beacon.json"
        return json.loads(written.read_text())["Profiles"][0]

    def test_the_template_ships_them_off(self):
        self.assertFalse(_render_profile_template()["Show Rich Tab Content"])

    def test_line_one_falls_back_to_the_shell_label(self):
        line = _render_profile_template()["Tab Content Lines"]["beacon.label"]["text"]
        self.assertIn("user.beacon_label? == null", line)
        self.assertIn("user.beacon_title?", line)

    def test_every_line_the_layout_shows_has_its_text(self):
        profile = _render_profile_template()
        slots = [slot["id"] for slot in profile["Tab Content Layout"]]
        self.assertEqual(slots, ["beacon.label", "beacon.task"])
        self.assertEqual(set(profile["Tab Content Lines"]), set(slots))

    def test_line_two_is_the_task_in_claudes_status_color(self):
        line = _render_profile_template()["Tab Content Lines"]["beacon.task"]
        self.assertEqual(line["text"],
                         r'<font color="\(statusColor)">\(user.beacon_task_line?)</font>')
        self.assertTrue(line["html"])

    def test_off_keeps_the_session_name_label(self):
        profile = self._write(rich=False)
        self.assertFalse(profile["Show Rich Tab Content"])
        self.assertFalse(profile["Allow Title Setting"])
        self.assertEqual(profile["Title Components"], 1)
        self.assertNotIn("Dynamic Profile Parent GUID", profile)

    def test_on_turns_the_lines_on_and_hands_titles_back(self):
        profile = self._write(rich=True, prefs={"Default Bookmark Guid": "USER-DEFAULT"})
        self.assertTrue(profile["Show Rich Tab Content"])
        for key in self.beacon.SESSION_NAME_PROFILE_KEYS:
            self.assertNotIn(key, profile)
        self.assertEqual(profile["Dynamic Profile Parent GUID"], "USER-DEFAULT")

    def test_once_beacon_is_the_default_the_parent_it_carries_stands(self):
        own = _render_profile_template()["Guid"]
        self._write(rich=True, prefs={"Default Bookmark Guid": "USER-DEFAULT"})
        for rich in (True, False):
            with self.subTest(rich=rich):
                profile = self._write(rich=rich, prefs={"Default Bookmark Guid": own})
                self.assertEqual(profile["Dynamic Profile Parent GUID"], "USER-DEFAULT")


class RichLayout(unittest.TestCase):
    """CLI-18d: with rich tabs on, beacon is the default profile, and the rows
    that fit or render a two-line session name drop out."""

    def setUp(self):
        self.iterm = _load_beacon_iterm()

    def _keys(self, **kw):
        return [s["key"] for s in self.iterm._recommended_layout(**kw)]

    def test_off_is_the_session_name_layout(self):
        keys = self._keys()
        self.assertNotIn("Default Bookmark Guid", keys)
        self.assertIn("HTMLTabTitles", keys)
        self.assertIn("DefaultTabBarHeight", keys)

    def test_on_makes_beacon_the_default_and_drops_the_title_rows(self):
        for style in self.iterm.TAB_STYLES:
            with self.subTest(style=style):
                layout = self.iterm._recommended_layout(style, rich=True)
                self.assertEqual(layout[0]["key"], "Default Bookmark Guid")
                self.assertEqual(layout[0]["want"], self.iterm.BEACON_PROFILE_GUID)
                self.assertEqual(self.iterm._SESSION_NAME_KEYS
                                 & {s["key"] for s in layout}, set())

    def test_padding_and_pane_title_bars_have_nothing_to_act_on(self):
        self.assertEqual(self._keys(rich=True),
                         self._keys(rich=True, padding=10, pane_title_bar=True))

    def test_the_flag_reaches_the_restart_helper(self):
        args = types.SimpleNamespace(tab_style="minimal", tab_font_size=16,
                                     tab_vertical_padding=0, pane_title_bar="off",
                                     rich_tabs="on")
        self.assertIs(self.iterm._layout_options(args)[-1], True)
        self.assertEqual(self.iterm._layout_flags(args)[-2:], ["--rich-tabs", "on"])

    def test_the_cli_names_the_profile_the_template_declares(self):
        self.assertEqual(self.iterm.BEACON_PROFILE_GUID, _render_profile_template()["Guid"])

    def test_the_default_profile_survives_a_reset(self):
        # CLI-20: clearing it would hand iTerm2 an arbitrary default profile.
        keys = {k for family in self.iterm.RESET_FAMILIES for k in family["keys"]}
        self.assertNotIn("Default Bookmark Guid", keys)

    def test_unset_sends_no_value(self):
        written = []
        with mock.patch.object(self.iterm, "_osc", side_effect=written.append):
            self.iterm.cmd_uservar(types.SimpleNamespace(name="beacon_label", value=None))
            self.iterm.cmd_uservar(types.SimpleNamespace(name="beacon_label", value=""))
        self.assertEqual(written, ["1337;SetUserVar=beacon_label",
                                   "1337;SetUserVar=beacon_label="])


class RichFill(RichTest):
    """TAB-05 / HOOK-03f: a rich tab's task line is drawn in Claude Code's
    status color, so it takes the modern fill whatever `tab.look` says, and the
    idle timer adds nothing to an iTerm2 pane."""

    def test_the_fill_is_the_modern_one_under_either_look(self):
        for look in self.beacon.TAB_LOOKS:
            with self.subTest(look=look), \
                    mock.patch.object(self.beacon, "_tab_look", return_value=look):
                self.assertEqual(self.beacon._tab_hex("working"),
                                 self.beacon.MODERN_TAB_FILL["working"])

    def _notify(self, kind):
        args = mock.Mock(event="Notification")
        with mock.patch.object(sys, "stdin", io.StringIO(json.dumps({"notification_type": kind}))):
            self.beacon.cmd_hook(args)

    def test_the_idle_prompt_is_dropped_in_an_iterm2_pane_under_either_look(self):
        for look in self.beacon.TAB_LOOKS:
            with self.subTest(look=look), \
                    mock.patch.object(self.beacon, "_tab_look", return_value=look):
                self.beacon.write_state("iterm_session_id", GUID)
                self._notify("idle_prompt")
                self.assertNotEqual(self.beacon.read_state("activity"), "blocked")

    def test_the_idle_prompt_still_blocks_outside_iterm2(self):
        self._notify("idle_prompt")
        self.assertEqual(self.beacon.read_state("activity"), "blocked")


class RichLead(RichTest):
    """TITLE-06 on a rich tab: a dev session leads with nothing, so its label
    starts flush with the lines under it and with a plain shell's label."""

    def test_a_dev_session_leads_with_nothing(self):
        self.beacon.apply({**_base_state()})
        self.assertEqual(self._label(), "acme/widget")

    def test_a_mode_leads_with_its_glyph(self):
        for mode, spec in self.beacon.MODE_SPECS.items():
            with self.subTest(mode=mode):
                self.beacon.apply({**_base_state(), "mode": mode})
                self.assertEqual(self._label(), f"{spec['glyph']} acme/widget")

    def test_background_work_keeps_its_hourglass(self):
        self.beacon.apply({**_base_state(), "activity": "background"})
        self.assertEqual(self._label(), f"{self.beacon.BACKGROUND_TITLE_LEAD}acme/widget")


class RichTaskLine(RichTest):
    """TITLE-08 line 2 carries the task, or a stood-down mode's note (TITLE-05a),
    as HTML (TITLE-05b), while the snapshot keeps the source text."""

    def test_apply_publishes_the_marked_up_task(self):
        self.beacon.apply({**_base_state(), "task": "ship **it**"})
        self.assertIn(("uservar", "beacon_task_line", "ship <b>it</b>"), self.cli_calls)
        self.assertEqual(self.beacon.read_state_json("resolved", {})["task_line"], "ship **it**")

    def test_a_note_takes_the_line(self):
        self.beacon.apply({**_base_state(), "task": "wiring", "task_nl": "back at 2"})
        self.assertIn(("uservar", "beacon_task_line", "back at 2"), self.cli_calls)

    def test_empty_task_collapses(self):
        self.beacon.apply({**_base_state(), "task": ""})
        self.assertIn(("uservar", "beacon_task_line", ""), self.cli_calls)


class RichConfig(BeaconTest):
    """CMD-32: `config tab.rich` sets the switch, cascades it to the profile,
    and offers the layout restart."""

    def setUp(self):
        super().setUp()
        self.config = self.data_dir / "cfg" / "config.json"
        for name, kw in (("_config_file", {"return_value": self.config}),
                         ("_offer_layout_restart", {}),
                         ("_is_iterm_installed", {"return_value": True}),
                         ("install_dynamic_profile", {"return_value": (True, "wrote beacon.json")}),
                         ("_iterm_version", {"return_value": ("3.7.10", (3, 7, 10))})):
            patcher = mock.patch.object(self.beacon, name, **kw)
            setattr(self, name.strip("_"), patcher.start())
            self.addCleanup(patcher.stop)

    def _run(self, *argv):
        args = self.beacon.argparse.Namespace(setting=argv[0] if argv else None,
                                              values=list(argv[1:]))
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            self.beacon.cmd_config(args)
        return buf.getvalue()

    def test_it_is_off_by_default(self):
        self.assertEqual(self._run("tab.rich").strip(), "off")
        self.assertFalse(self.beacon._rich_tabs())

    def test_on_is_stored_cascaded_and_offered(self):
        self._run("tab.rich", "on")
        self.assertEqual(json.loads(self.config.read_text()), {"tab": {"rich": True}})
        self.assertTrue(self.beacon._rich_tabs())
        self.install_dynamic_profile.assert_called_once_with()
        self.offer_layout_restart.assert_called_once_with()

    def test_reset_removes_it(self):
        self._run("tab.rich", "on")
        self._run("tab.rich", "reset")
        self.assertFalse(self.beacon._rich_tabs())
        self.assertNotIn("tab", json.loads(self.config.read_text()))

    def test_resetting_every_tab_setting_cascades_it_too(self):
        self._run("tab.rich", "on")
        self.install_dynamic_profile.reset_mock()
        self._run("tab", "reset")
        self.install_dynamic_profile.assert_called_once_with()

    def test_it_reaches_the_layout_and_the_shell(self):
        self._run("tab.rich", "on")
        self.assertEqual(self.beacon._layout_args()[-2:], ["--rich-tabs", "on"])
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            self.beacon.cmd_shell_init(None)
        self.assertIn("_BEACON_RICH_TABS=1", buf.getvalue())

    def test_a_malformed_value_reads_as_off(self):
        self.config.parent.mkdir(parents=True)
        self.config.write_text(json.dumps({"tab": {"rich": "yes"}}))
        self.assertFalse(self.beacon._rich_tabs())


class ClaudeStatusReportsReachTheTab(BeaconTest):
    """RENDER-06c: a rich task line's color is Claude Code's own report, which
    one env var turns off. install and doctor say so and leave the file alone."""

    def setUp(self):
        super().setUp()
        self.settings = self.data_dir / "claude-settings.json"
        patcher = mock.patch.object(self.beacon, "CLAUDE_SETTINGS", self.settings)
        patcher.start()
        self.addCleanup(patcher.stop)

    def test_unset_is_quiet(self):
        self.assertIsNone(self.beacon._claude_status_off())

    def test_set_names_the_fix_and_writes_nothing(self):
        body = json.dumps({"env": {self.beacon.PROGRAM_STATUS_ENV: "1"}})
        self.settings.write_text(body)
        why = self.beacon._claude_status_off()
        self.assertIn(self.beacon.PROGRAM_STATUS_ENV, why)
        self.assertEqual(self.settings.read_text(), body)

    def test_unparseable_settings_are_reported(self):
        self.settings.write_text("{not json")
        self.assertIn("unreadable", self.beacon._claude_status_off())


class ITermVersionGate(BeaconTest):
    """NFR-13: rich tabs need iTerm2 3.7.10; the session-name label needs no
    particular release."""

    def _app(self, version):
        app = self.data_dir / "iTerm.app"
        (app / "Contents").mkdir(parents=True, exist_ok=True)
        with open(app / "Contents" / "Info.plist", "wb") as f:
            plistlib.dump({"CFBundleShortVersionString": version}, f)
        return app

    def test_an_older_iterm2_is_named_with_the_way_out(self):
        with mock.patch.object(self.beacon, "_iterm_app_path", return_value=self._app("3.7.8")):
            why = self.beacon._iterm_too_old_for_rich()
        self.assertIn("3.7.8", why)
        self.assertIn("3.7.10", why)
        self.assertIn("tab.rich off", why)

    def test_the_minimum_and_later_pass(self):
        for version in ("3.7.10", "3.7.11beta1", "3.8.0", "3.7.20261212-nightly"):
            with self.subTest(version=version), \
                    mock.patch.object(self.beacon, "_iterm_app_path", return_value=self._app(version)):
                self.assertIsNone(self.beacon._iterm_too_old_for_rich())

    def test_an_unreadable_version_is_not_refused(self):
        with mock.patch.object(self.beacon, "_iterm_app_path", return_value=self._app("unknown")):
            self.assertIsNone(self.beacon._iterm_too_old_for_rich())


if __name__ == "__main__":
    unittest.main()
