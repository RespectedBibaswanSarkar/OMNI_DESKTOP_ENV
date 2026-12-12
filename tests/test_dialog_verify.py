from types import SimpleNamespace as NS

from omni.control.types import Action, Element, Observation
from omni.control.verify import default_check


def _obs(*names):
    return Observation(source="t", window="w", elements=[Element(ref=n, role="button", name=n) for n in names])


def test_clicking_save_is_verified_only_when_the_button_disappears():
    check = default_check(Action("click", target="Save", role="button", app="notepad"))
    before = _obs("Save", "Cancel")
    assert check(before, _obs("Save", "Cancel", "Yes", "No"))[0] is False      # replace prompt appeared
    assert check(before, _obs("Text editor"))[0] is True                       # dialog closed


def test_clicking_a_menu_still_uses_the_changed_check():
    check = default_check(Action("click", target="File", app="notepad"))
    assert check(_obs("File"), _obs("File", "Save as"))[0] is True

def test_a_save_button_without_a_dialog_keeps_the_changed_check():
    check = default_check(Action("click", target="Save", app="editor"))
    assert check(_obs("Save", "Body"), _obs("Save", "Body", "Saved!"))[0] is True

def test_raw_type_default_check_is_labelled_not_verifiable():
    from omni.control.verify import default_check
    ok, why = default_check(Action("type", text="abc", mode="raw", app="x"))(None, None)
    assert ok is True and "not verifiable" in why