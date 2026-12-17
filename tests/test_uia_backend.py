"""UIA backend logic against a simulated UI Automation tree (no Windows needed)."""
from __future__ import annotations

from types import SimpleNamespace

from omni.control.backends.uia import UIABackend
from omni.control.types import Action


class Pattern:
    def __init__(self, ctl, writable):
        self.ctl, self.writable = ctl, writable

    @property
    def Value(self):
        return self.ctl.text

    def SetValue(self, text):
        if not self.writable:
            return False
        self.ctl.text = text
        return True


class Ctl:
    log: list = []

    def __init__(self, name, ctype="PaneControl", children=(), text=None, writable=False, handle=0, pid=0, on_click=None):
        self.Name, self.ControlTypeName, self._children = name, ctype, list(children)
        self.text, self.writable, self.NativeWindowHandle = text, writable, handle
        self.ProcessId, self.on_click = pid, on_click
        self.IsEnabled, self.AutomationId = True, ""
        self.BoundingRectangle = SimpleNamespace(left=0, top=0, right=10, bottom=10)

    def GetChildren(self): return self._children
    def GetValuePattern(self): return Pattern(self, self.writable)
    def SetFocus(self): Ctl.log.append(("focus", self.Name))
    SetActive = SetFocus
    def Click(self, waitTime=0.5):
        Ctl.log.append(("click", self.Name))
        if self.on_click:
            self.on_click()
    def SendKeys(self, text, interval=0.0, waitTime=0.5):
        """Simulates uiautomation: {Ctrl}a selects all, {{} {}} {Enter} {Tab} are literal escapes."""
        Ctl.log.append(("keys", self.Name, text))
        if text.startswith("{Ctrl}a"):
            self.text, text = "", text[len("{Ctrl}a"):]
        typed, i = "", 0
        while i < len(text):
            for token, char in (("{{}", "{"), ("{}}", "}"), ("{Enter}", "\n"), ("{Tab}", "\t")):
                if text.startswith(token, i):
                    typed, i = typed + char, i + len(token)
                    break
            else:
                if text[i] == "{":                    # an unescaped brace would be a special key
                    Ctl.log.append(("SPECIAL-KEY", text[i:]))
                    return
                typed, i = typed + text[i], i + 1
        self.text = (self.text or "") + typed


def build():
    Ctl.log = []
    editor = Ctl("Text editor", "DocumentControl", text="", writable=False)      # Notepad-like: SetValue refused
    popup = Ctl("", "WindowControl", [Ctl("Save as", "MenuItemControl"), Ctl("Exit", "MenuItemControl")], handle=3, pid=2)
    file_item = Ctl("File", "MenuItemControl", on_click=lambda: root._children.append(popup)
                    if popup not in root._children else None)
    notepad = Ctl("Untitled - Notepad", "WindowControl", [file_item, editor], handle=2, pid=2)
    shell = Ctl("Windows PowerShell", "WindowControl", [Ctl("Minimize", "ButtonControl")], handle=1, pid=1)
    other = Ctl("Calculator", "WindowControl", [Ctl("Equals", "ButtonControl")], handle=4, pid=3)
    root = Ctl("Desktop", children=[shell, notepad, other])

    def walk(control, includeTop=False, maxDepth=99, _d=0):
        if includeTop:
            yield control, 0
        for child in control.GetChildren():
            yield child, _d + 1
            yield from walk(child, False, maxDepth, _d + 1)

    def send_keys(keys, interval=0.0, waitTime=0.5, charMode=True):
        Ctl.log.append(("global-keys", keys))
        if keys == "{Escape}" and popup in root._children:       # Escape closes the open menu
            root._children.remove(popup)

    auto = SimpleNamespace(GetRootControl=lambda: root, GetForegroundControl=lambda: shell, WalkControl=walk,
                           SendKeys=send_keys)
    backend = UIABackend()
    backend._auto = auto
    backend._popup = popup
    return backend, editor, shell, notepad


def test_app_name_matches_title_case_insensitively_not_the_foreground_window():
    backend, _editor, shell, notepad = build()
    assert backend._window("notepad") is notepad          # the real bug: used to fall back to the shell
    obs = backend.observe("notepad")
    assert obs.window == "Untitled - Notepad" and {e.name for e in obs.elements} >= {"File", "Text editor"}


def test_missing_app_never_falls_back_to_the_foreground_window():
    backend, *_ = build()
    obs = backend.observe("mspaint")
    assert obs.window is None and obs.elements == []
    performed, detail = backend.act(Action("type", target="Text editor", text="x", app="mspaint"))
    assert performed is False and "no open window" in detail
    assert Ctl.log == []                                   # nothing was touched anywhere


def test_no_app_means_foreground_window_explicitly():
    backend, _e, shell, _n = build()
    assert backend._window(None) is shell


def test_typing_inserts_at_the_caret_and_never_destroys_existing_text():
    backend, editor, _shell, _n = build()
    editor.text = "my important notes. "
    performed, _ = backend.act(Action("type", target="Text editor", text="hello from OMNI", app="notepad"))
    assert performed and editor.text == "my important notes. hello from OMNI"
    assert all(entry[1] != "Windows PowerShell" for entry in Ctl.log if len(entry) > 1)
    assert backend.observe("notepad").find("Text editor").value.endswith("hello from OMNI")


def test_typing_twice_appends_twice_even_when_the_control_accepts_setvalue():
    backend, editor, *_ = build()
    editor.writable = True                                   # SetValue would REPLACE; insert must not use it
    for _ in range(2):
        backend.act(Action("type", target="Text editor", text="ABC", app="notepad"))
    assert editor.text == "ABCABC"


def test_text_containing_braces_is_typed_literally_not_as_key_presses():
    backend, editor, *_ = build()
    backend.act(Action("type", target="Text editor", text="{Win}r {Ctrl}a } {", app="notepad"))
    assert editor.text == "{Win}r {Ctrl}a } {"
    assert not any(entry[0] == "SPECIAL-KEY" for entry in Ctl.log)


def test_newlines_and_tabs_become_real_keys():
    backend, editor, *_ = build()
    backend.act(Action("type", target="Text editor", text="a\nb\tc", app="notepad"))
    assert editor.text == "a\nb\tc"


def test_replace_mode_uses_setvalue_when_accepted_and_select_all_otherwise():
    backend, editor, *_ = build()
    editor.text, editor.writable = "old", True
    backend.act(Action("type", target="Text editor", text="direct", app="notepad", mode="replace"))
    assert editor.text == "direct" and not any(e[0] == "keys" for e in Ctl.log)
    editor.writable = False
    backend.act(Action("type", target="Text editor", text="via keys", app="notepad", mode="replace"))
    assert editor.text == "via keys" and ("keys", "Text editor", "{Ctrl}avia keys") in Ctl.log


def test_key_with_app_focuses_that_window_first():
    backend, *_ = build()
    backend.act(Action("key", key="ctrl+s", app="notepad"))
    assert Ctl.log[0] == ("focus", "Untitled - Notepad") and Ctl.log[-1][0] == "global-keys"


def test_open_menu_popup_is_visible_and_other_processes_are_not():
    backend, *_ = build()
    assert "Save as" not in {e.name for e in backend.observe("notepad").elements}      # menu closed
    backend.act(Action("click", target="File", app="notepad"))
    names = {e.name for e in backend.observe("notepad").elements}
    assert {"Save as", "Exit", "Text editor"} <= names                                  # popup now seen
    assert "Equals" not in names and "Minimize" not in names                            # other apps never included


def test_menu_open_and_close_are_both_verifiable_through_the_ladder():
    from omni.control import ControlLadder, MethodStats, ResourceState, deny_all
    backend, *_ = build()
    backend.available = lambda: True                                                    # pretend we are on Windows
    lad = ControlLadder([backend], stats=MethodStats(), confirm=deny_all, resource_state=lambda: ResourceState(),
                        settle_s=0.0, sleep=lambda _s: None)
    opened = lad.execute(Action("click", target="File", app="notepad"), app="notepad")
    assert opened.ok and opened.verified                                                # popup appeared
    closed = lad.execute(Action("key", key="escape", app="notepad"), app="notepad")
    assert closed.ok and closed.verified and not closed.uncertain                       # popup disappeared
    assert [e[0] for e in Ctl.log].count("global-keys") == 1                            # Escape sent exactly once


def test_find_prefers_the_open_popup_over_the_main_window():
    backend, *_ = build()
    backend.act(Action("click", target="File", app="notepad"))
    control = backend._find(Action("click", target="Exit", app="notepad"))
    assert control is not None and control.Name == "Exit"


def _noisy_notepad(backend_tuple, text_lines=150):
    """Notepad-like tree: lots of text/scrollbar noise BEFORE the menu flyout in walk order."""
    backend, editor, shell, notepad = backend_tuple
    noise = [Ctl(f"line {i}", "TextControl") for i in range(text_lines)]
    noise += [Ctl("Vertical Large Decrease", "ButtonControl"), Ctl("Vertical Thumb", "ThumbControl"),
              Ctl("Vertical", "ScrollBarControl")]
    flyout = Ctl("Popup", "PaneControl", [
        Ctl("Save as", "MenuItemControl", [Ctl("Save as", "TextControl")]),
        Ctl("Exit", "MenuItemControl", [Ctl("Exit", "TextControl")])])
    notepad._children.extend(noise + [flyout])
    return backend


def test_menu_items_are_not_starved_by_a_large_tree_of_text_and_scrollbar_noise():
    obs = _noisy_notepad(build()).observe("notepad")
    names = [e.name for e in obs.elements]
    assert "Save as" in names and "Exit" in names and "Text editor" in names
    assert not any(n.startswith("Vertical") for n in names)                # scrollbar parts dropped
    assert names.count("Save as") == 1                                      # duplicate TextBlock label dropped
    assert obs.truncated is True                                            # 150 text lines exceed the text budget


def test_truncated_views_say_so_and_still_detect_a_menu_appearing():
    backend = _noisy_notepad(build())
    backend.MAX_INTERACTIVE = 2                                             # force interactive truncation too
    closed = backend.observe("notepad")
    assert closed.truncated and "truncated" in closed.summary()
    notepad_children = backend._auto.GetRootControl().GetChildren()[1]._children
    menu = next(c for c in notepad_children if c.Name == "Popup")
    notepad_children.remove(menu)                                           # "close" the menu
    without = backend.observe("notepad")
    assert closed.role_counts["menuitem"] > without.role_counts.get("menuitem", 0)
    assert closed.fingerprint() != without.fingerprint()                    # change seen despite the cut-off list


def test_observation_budget_is_bounded_even_for_huge_trees():
    backend = _noisy_notepad(build(), text_lines=5000)
    obs = backend.observe("notepad")
    assert sum(obs.role_counts.values()) <= backend.MAX_VISIT and obs.truncated


def test_truncation_message_reports_how_much_was_read():
    backend = _noisy_notepad(build())
    obs = backend.observe("notepad")
    assert obs.truncated and obs.visited > 100
    assert f"inspected {obs.visited} nodes" in obs.summary()


def _counting(backend):
    """Wrap the fake WalkControl so tests can count full tree walks."""
    real = backend._auto.WalkControl
    calls = {"n": 0}

    def walk(*args, **kwargs):
        calls["n"] += 1
        return real(*args, **kwargs)

    backend._auto.WalkControl = walk
    return calls


def test_act_reuses_the_element_found_by_the_preceding_observation():
    backend, *_ = build()
    backend.observe("notepad")
    walks = _counting(backend)
    performed, _ = backend.act(Action("click", target="File", app="notepad"))
    assert performed and walks["n"] == 0                       # no second full walk
    assert ("click", "File") in Ctl.log


def test_without_a_fresh_observation_act_still_finds_the_element():
    backend, *_ = build()
    walks = _counting(backend)
    performed, _ = backend.act(Action("click", target="File", app="notepad"))
    assert performed and walks["n"] >= 1


def test_stale_or_foreign_cache_entries_fall_back_to_a_fresh_search():
    backend, *_ = build()
    backend.observe("notepad")
    backend._cache["time"] -= 60                               # too old
    assert backend._cached_find(Action("click", target="File", app="notepad")) is None
    backend.observe("notepad")
    assert backend._cached_find(Action("click", target="File", app="somethingelse")) is None

    backend.observe("notepad")
    item = backend._cache["items"][0]
    class Gone:                                                # a handle whose element disappeared
        @property
        def IsEnabled(self):
            raise OSError("element not available")
    backend._cache["items"][0] = (item[0], item[1], Gone())
    walks = _counting(backend)
    performed, _ = backend.act(Action("click", target=item[1], app="notepad"))
    assert performed and walks["n"] >= 1                       # fell back to walking, still succeeded


def test_cached_lookup_prefers_the_popup_like_the_walk_does():
    backend, *_ = build()
    backend.act(Action("click", target="File", app="notepad"))  # opens the popup
    backend.observe("notepad")
    control = backend._cached_find(Action("click", target="Exit", app="notepad"))
    assert control is not None and control.Name == "Exit"



def test_dialog_with_focus_is_not_pushed_behind_the_main_window():
    backend, _e, _shell, _n = build()
    backend._auto.GetForegroundControl = lambda: backend._popup      # a dialog of the same app has focus
    backend.act(Action("key", key="Escape", app="notepad"))
    assert ("focus", "Untitled - Notepad") not in Ctl.log
    assert any(e[0] == "global-keys" for e in Ctl.log)


def test_main_window_is_not_read_twice_when_the_tree_hands_out_fresh_objects():
    import copy
    backend, *_ = build()
    real = backend._auto
    root = real.GetRootControl()

    class Fresh:
        def GetChildren(self):
            return [copy.copy(c) for c in root.GetChildren()]

    real.GetRootControl = lambda: Fresh()
    obs = backend.observe("notepad")
    assert obs.windows.count("Untitled - Notepad") == 1
    assert [e.name for e in obs.elements].count("File") == 1

def _dialog_backend():
    backend, editor, shell, notepad = build()
    label = Ctl("File name:", "TextControl")
    combo = Ctl("File name:", "ComboBoxControl")
    box = Ctl("File name:", "EditControl", text="Untitled", writable=True)
    notepad._children.extend([label, combo, box])
    return backend, box, label, combo


def test_fresh_lookup_honours_the_requested_role():
    backend, box, _l, _c = _dialog_backend()
    found = backend._find(Action("type", target="File name:", role="edit", app="notepad"))
    assert found is box


def test_cached_lookup_honours_the_requested_role():
    backend, box, _l, _c = _dialog_backend()
    backend.observe("notepad")
    found = backend._cached_find(Action("type", target="File name:", role="edit", app="notepad"))
    assert found is box


def test_typing_fails_when_the_text_did_not_land_in_the_control():
    backend, box, _l, _c = _dialog_backend()
    box.writable = False                                                 # SetValue refused, so keystrokes are needed
    box.SendKeys = lambda text, interval=0.0, waitTime=0.5: None       # keystrokes go elsewhere
    performed, detail = backend.act(Action("type", target="File name:", role="edit", text="abc", app="notepad", mode="replace"))
    assert performed is True and "read-back mismatch" in detail

def test_typing_uses_the_slower_interval():
    from omni.control.backends import uia
    assert uia._TYPE_INTERVAL >= 0.05
    src = open(uia.__file__, encoding="utf-8").read()
    assert "interval=0.01" not in src


def test_paste_mode_is_a_valid_unsafe_to_repeat_action():
    a = Action("type", target="Text editor", text="x", mode="paste")
    assert a.repeat_unsafe is True


def test_paste_mode_sets_clipboard_sends_ctrl_v_and_restores():
    backend, editor, _s, _n = build()
    clip = {"text": "old clipboard"}
    backend._auto.SetClipboardText = lambda t: clip.__setitem__("text", t)
    backend._auto.GetClipboardText = lambda: clip["text"]
    seen = []
    def keys(text, interval=0.0, waitTime=0.5):
        seen.append((text, clip["text"]))
        editor.text = (editor.text or "") + clip["text"]
    editor.SendKeys = keys
    performed, detail = backend.act(Action("type", target="Text editor", text="hello from OMNI bench", app="notepad", mode="paste"))
    assert performed is True, detail
    assert seen == [("{Ctrl}v", "hello from OMNI bench")]
    assert editor.text == "hello from OMNI bench"
    assert clip["text"] == "old clipboard"

def test_raw_type_is_valid_and_unsafe_to_repeat():
    a = Action("type", text="x", mode="raw", app="notepad")
    assert a.repeat_unsafe is True


def test_raw_type_sends_to_the_focused_window_of_that_app():
    backend, _e, _s, notepad = build()
    backend._auto.GetForegroundControl = lambda: notepad
    performed, detail = backend.act(Action("type", text="abc", mode="raw", app="notepad"))
    assert performed is True, detail
    assert ("global-keys", "abc") in Ctl.log


def test_raw_type_refuses_when_another_app_has_focus():
    backend, *_ = build()                      # foreground is the shell, not notepad
    performed, detail = backend.act(Action("type", text="abc", mode="raw", app="notepad"))
    assert performed is False and "foreground" in detail
    assert not any(e[0] == "global-keys" and e[1] == "abc" for e in Ctl.log)


def test_raw_type_without_an_app_is_refused():
    backend, *_ = build()
    performed, _d = backend.act(Action("type", text="abc", mode="raw"))
    assert performed is False

def test_exact_name_beats_an_earlier_substring_match():
    backend, _e, _s, notepad = build()
    dark = Ctl("Dark red", "ListItemControl")
    red = Ctl("Red", "ListItemControl")
    notepad._children.extend([dark, red])
    assert backend._find(Action("click", target="Red", app="notepad")) is red
    backend.observe("notepad")
    assert backend._cached_find(Action("click", target="Red", app="notepad")) is red

def test_garbled_typing_is_sent_once_and_never_retried_through_the_ladder():
    from omni.control import ControlLadder, MethodStats, ResourceState, deny_all
    backend, box, _s, _n = build()
    sends = []
    def garble(text, interval=0.0, waitTime=0.5):
        sends.append(text)
        box.text = (box.text or "") + "x"             # wrong characters land in the control
    box.SendKeys = garble
    backend.available = lambda: True
    lad = ControlLadder([backend], stats=MethodStats(), confirm=deny_all,
                        resource_state=lambda: ResourceState(), settle_s=0.0, sleep=lambda _s: None)
    r = lad.execute(Action("type", target="Text editor", text="abc", app="notepad"), app="notepad")
    assert len(sends) == 1
    assert r.ok is False and r.uncertain is True