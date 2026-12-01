"""Shared helpers for the cross-platform GUI tests (pyguitest, `gui` dependency group).

A test opens the app with `FletGui`, then reads texts, acts on named elements and
takes screenshots through it. It works on Windows (UI Automation), macOS (the
Accessibility tree) and Linux (AT-SPI):

    with FletGui(output, title="SafeFlight") as app:
        app.wait_for_text("MODO:")
        app.click("Mostrar u ocultar controles")
        app.screenshot("sidebar")
        app.close()

Every run gets a fresh configuration and log folder under `output`, and the
Flet client window is closed on the way out even when the test fails (it is a
separate process and outlives a killed backend).

macOS: grant Accessibility and Screen Recording to the program that runs the
tests (Terminal, VS Code) in System Settings > Privacy & Security.
"""

from __future__ import annotations

import contextlib
import json
import os
import re
import signal
import sys
import time
from pathlib import Path

import pyguitest

ROOT = Path(__file__).resolve().parents[2]
APP = ROOT / "src" / "safeflight" / "app.py"


def enable_accessibility(pid):
    """macOS: switch on the Flutter semantics tree, as VoiceOver does.

    Flutter's macOS embedder publishes no tree until an assistive client sets
    AXEnhancedUserInterface on the app (flutter/flutter#196631). The call
    reports kAXErrorNotImplemented (-25208) yet works; it only takes once the
    engine is running, so callers repeat it. Elsewhere the tree is always on.
    """
    if sys.platform != "darwin":
        return
    from ApplicationServices import AXUIElementCreateApplication, AXUIElementSetAttributeValue
    from CoreFoundation import kCFBooleanTrue

    AXUIElementSetAttributeValue(
        AXUIElementCreateApplication(pid), "AXEnhancedUserInterface", kCFBooleanTrue
    )


def element_texts(element):
    """Every text an element exposes: accessible name, description and value text."""
    out = []
    for attr in ("name", "description", "text"):
        with contextlib.suppress(Exception):
            value = getattr(element, attr)
            if isinstance(value, str) and value.strip():
                out.append(value.strip())
    return out


class FletGui:
    """One SafeFlight window under test: launch, observe, act, close."""

    def __init__(
        self,
        output: Path,
        *,
        title: str,
        args: tuple[str, ...] = (),
        executable: Path | None = None,
        source: Path | None = None,
        cwd: Path | None = None,
    ):
        self.output = Path(output).resolve()
        self.title = re.compile(rf"^{re.escape(title)}$")
        self.args = list(args)
        self.executable = Path(executable).resolve() if executable else None
        self.source = Path(source).resolve() if source else APP
        self.cwd = cwd
        self.config = self.output / "config"
        self.logs = self.output / "logs"
        self.console_path = self.output / "console.txt"
        self.gui = None
        self.process = None
        self.window = None
        self.root = None

    # --- lifecycle ---------------------------------------------------------------

    def prepare(self):
        """Create a fresh output and configuration folder; call before writing config files."""
        if not self.config.exists():
            self.output.mkdir(parents=True, exist_ok=False)
            self.config.mkdir()
        return self.config

    def __enter__(self):
        self.prepare()
        env = {
            **os.environ,
            "ENV_MODE": "dev",
            "PYTHONUNBUFFERED": "1",
            "SAFEFLIGHT_CONFIG_DIR": str(self.config),
            "SAFEFLIGHT_LANG": "es",  # the checks look for the Spanish texts
            "SAFEFLIGHT_LOG_DIR": str(self.logs),
        }
        for name in ("SIM_CONN_STR", "REAL_CONN_STR"):
            env.pop(name, None)
        command = (
            [str(self.executable)] if self.executable else [sys.executable, "-B", str(self.source)]
        )
        self.gui = pyguitest.connect()
        assert not self.gui.find_windows(self.title), "Close the existing window first"
        self._console = self.console_path.open("w", encoding="utf-8")
        try:
            self.process = self.gui.start_app(
                [*command, *self.args],
                env=env,
                cwd=self.cwd or ROOT,
                stdout=self._console,
                stderr=self._console,
            )
            self.window = self.gui.expect_window(self.title, timeout=60)
            self.gui.focus_window(self.window)
            # The window can be listed before its accessibility element exists.
            self.root = self.wait(self._window_element, 30, "Window accessibility element")
        except BaseException:
            self.__exit__(*sys.exc_info())
            raise
        return self

    def _window_element(self):
        with contextlib.suppress(pyguitest.WindowNotFound):
            return self.gui.window_element(self.title)
        return None

    def __exit__(self, *exc):
        steps = {}
        # The Flet client is a separate process: do not leave its window behind.
        # It goes first: a backend whose client is gone shuts down quickly.
        start = time.monotonic()
        if self.window:
            with contextlib.suppress(Exception):
                if self.gui.is_window_open(self.window):
                    os.kill(self.window.pid, signal.SIGTERM)
        steps["client"] = time.monotonic() - start
        start = time.monotonic()
        with contextlib.suppress(Exception):
            if self.process and self.process.is_running():
                self.process.stop(timeout=10)
        steps["backend"] = time.monotonic() - start
        with contextlib.suppress(Exception):
            self._console.close()
        start = time.monotonic()
        with contextlib.suppress(Exception):
            self.gui.close()
        steps["session"] = time.monotonic() - start
        if any(v > 5 for v in steps.values()):
            print("slow cleanup:", {k: round(v, 1) for k, v in steps.items()}, file=sys.stderr)
        return False

    def close(self, timeout=20):
        """Close the window as a user would; returns the backend's exit code."""
        for attempt in range(5):
            try:
                self.gui.close_window(self.window)
                break
            except pyguitest.CapabilityUnsupported:
                # macOS: AX can answer "cannot complete" (-25204) while the app is busy,
                # sometimes after closing the window anyway. Ask again only if still open.
                time.sleep(1)
                if not self.gui.is_window_open(self.window):
                    break
                if attempt == 4:
                    raise
        assert self.gui.wait_window_close(self.window, timeout=timeout), "Window did not close"
        return self.process.wait(timeout=timeout)

    # --- observing ---------------------------------------------------------------

    def alive(self):
        return self.process.poll() is None

    def wait(self, predicate, timeout=30, what="GUI condition"):
        """Poll `predicate` (re-enabling accessibility on macOS) until true; fail if the app exits."""
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            assert self.alive(), "Application exited unexpectedly"
            enable_accessibility(self.window.pid)
            value = predicate()
            if value:
                return value
            time.sleep(0.5)
        raise TimeoutError(f"{what} timed out after {timeout} s")

    def elements(self):
        return self.gui.elements(within=self.root)

    def texts(self):
        return [t for e in self.elements() for t in element_texts(e)]

    def has_text(self, text, *, exact=True):
        texts = self.texts()
        return text in texts if exact else any(text in t for t in texts)

    def wait_for_text(self, text, *, exact=False, timeout=60):
        return self.wait(lambda: self.has_text(text, exact=exact), timeout, f"Text {text!r}")

    def find_text(self, predicate, timeout=10):
        """The first text matching `predicate` within `timeout`, or None (no failure)."""
        with contextlib.suppress(TimeoutError):
            return self.wait(
                lambda: next((t for t in self.texts() if predicate(t)), None), timeout, "text"
            )
        return None

    def wait_gone(self, text, *, exact=True, timeout=20):
        return self.wait(lambda: not self.has_text(text, exact=exact), timeout, f"{text!r} gone")

    def console(self):
        self._console.flush()
        return self.console_path.read_text(encoding="utf-8", errors="replace")

    def named(self, name, role=None):
        """The single element with this accessible name (a tooltip may add a second node)."""
        matches = [
            e
            for e in self.elements()
            if name in element_texts(e) and (role is None or e.role == role)
        ]
        actionable = [e for e in matches if e.actions] or matches
        assert actionable, f"No element named {name!r}"
        return actionable[0]

    FIELD_ROLES = ("entry", "edit", "text field", "password text", "AXTextField")

    def field(self, label):
        """The text field labelled `label`.

        Windows names the field itself; on macOS Flutter drops a text field's label
        (flutter/flutter#197101), so the app wraps fields in a node named after it
        and the field is that node's descendant.
        """
        for element in self.elements():
            if label not in element_texts(element):
                continue
            if element.role in self.FIELD_ROLES:
                return element
            stack = list(element.children or [])
            while stack:
                child = stack.pop(0)
                if child.role in self.FIELD_ROLES:
                    return child
                stack.extend(child.children or [])
        raise AssertionError(f"No text field labelled {label!r}")

    def field_value(self, label):
        """The field's text. Not reliable on macOS: Flutter reports stale or swapped
        values there (checked by typing: the screen showed the right text, the
        accessible values did not), so on macOS check results some other way, such
        as the file the app saves or a label it updates."""
        element = self.field(label)
        for value in (element.text, element.value):
            if isinstance(value, str):
                return value
        return ""

    def value(self, label):
        """The value of a node the app names `label` (ft.Semantics(label=..., value=...)).

        Unlike field_value, this is current on every system: the app sets it itself.
        """
        element = self.wait(
            lambda: next((e for e in self.elements() if e.name == label), None), 10, label
        )
        for value in (element.text, element.value):
            if isinstance(value, str) and value:
                return value
        return ""

    def select(self, label, option, timeout=10):
        """Choose `option` in the dropdown named `label`.

        Flutter dropdowns do not open through their accessible action, so the pointer
        clicks them as a person would; the option, once listed, has an action of its own.
        """
        x, y, w, h = self.gui.extents(self.named(label))
        self.gui.focus_window(self.window)
        time.sleep(0.3)
        self.gui.move_mouse(x + w // 2, y + h // 2)
        time.sleep(0.3)  # hover first: an immediate press can be lost
        self.gui.click()
        choice = self.wait(
            lambda: next(
                (
                    e
                    for e in self.elements()
                    if option in element_texts(e) and label not in element_texts(e)
                ),
                None,
            ),
            timeout,
            f"Option {option!r}",
        )
        choice.click()
        self.wait(
            lambda: option in element_texts(self.named(label)), timeout, f"{label} = {option}"
        )

    def type_into(self, label, text):
        """Replace a field's text by typing, as a user does; checks the field shows it."""
        element = self.field(label)
        try:
            element.focus()
        except Exception:
            element.click()
        time.sleep(0.4)
        self.gui.send_keys("#(a)" if sys.platform == "darwin" else "^(a)")
        time.sleep(0.2)
        self.gui.type_text(text)
        time.sleep(0.6)
        if sys.platform != "darwin":  # see field_value
            shown = self.field_value(label)
            assert shown == text, f"{label}: typed {text!r}, field shows {shown!r}"

    def extents(self, element):
        """Element rectangle (x, y, width, height) relative to the window's screenshot."""
        wx, wy, _, _ = self.gui.geometry(self.window)
        x, y, w, h = self.gui.extents(element)
        return x - wx, y - wy, w, h

    # --- acting ------------------------------------------------------------------

    def maximize(self):
        """Use the whole screen, as the Windows tests did: more of the UI is in view.

        macOS has no maximize here (WINDOW_MAXIMIZE unsupported): the window is
        moved and resized to the main screen instead, leaving room for the menu bar.
        """
        try:
            self.gui.maximize_window(self.window)
        except pyguitest.CapabilityUnsupported:
            screen = self.gui.screens()[0]
            self.gui.move_window(self.window, 0, 40)
            self.gui.resize_window(self.window, screen.width, screen.height - 60)
        time.sleep(1)
        self.gui.focus_window(self.window)

    def click(self, name, role=None):
        """Act on a named element through its accessible action (Invoke, AXPress...)."""
        self.named(name, role).click()
        time.sleep(0.4)

    def scroll_into_view(self, name):
        """Best effort: ask the toolkit to scroll the element into view, if it can."""
        element = self.named(name)
        for action in element.actions:
            if "scroll" in action.lower():
                with contextlib.suppress(Exception):
                    element.do_action(action)
                    time.sleep(0.4)
                return True
        return False

    def pick_file(self, button, path, timeout=20):
        """Press `button`, then choose `path` in the native Open dialog it shows.

        The dialog is a separate window of the client titled "Importar ...". The path
        is typed where each system takes one: macOS Cmd+Shift+G (Go to folder), GTK
        Ctrl+L (location), Windows the file name box, focused when the dialog opens.
        """
        before = {w.handle for w in self.gui.windows()}
        self.scroll_into_view(button)
        self.click(button)

        def dialog():
            return next(
                (
                    w
                    for w in self.gui.windows()
                    if w.handle not in before and w.title.startswith("Importar")
                ),
                None,
            )

        window = self.wait(dialog, timeout, "Open dialog")
        self.gui.focus_window(window)
        time.sleep(1)
        if sys.platform == "darwin":
            self.gui.send_keys("#(+(g))")
            time.sleep(1)
        elif sys.platform.startswith("linux"):
            self.gui.send_keys("^(l)")
            time.sleep(0.5)
        self.gui.type_text(str(Path(path).resolve()))
        time.sleep(0.5)
        self.gui.tap_key("Return")
        if sys.platform == "darwin":
            time.sleep(1)  # the Go-to sheet selects the file; the second Return opens it
            self.gui.tap_key("Return")
        assert self.gui.wait_window_close(window, timeout=timeout), "Open dialog did not close"
        time.sleep(1.5)

    def screenshot(self, name):
        self.gui.focus_window(self.window)
        time.sleep(0.3)
        path = self.output / f"{name}.png"
        self.gui.screenshot(str(path), window=self.window)
        return path


def write_report(output, report):
    path = Path(output) / "report.json"
    path.write_text(json.dumps(report, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    print(json.dumps(report, indent=2, ensure_ascii=False))
