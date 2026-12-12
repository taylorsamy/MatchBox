"""
Rule editors for the desktop GUI: the Companion mappings and the music rules as rows of
dropdowns (a scoring system message, then an action for it) instead of a text box.

The settings stay the text MatchBox has always stored (``companion_mappings``, ``music_rules``,
parsed by ``companion.parse_mappings`` / ``music.parse_rules``); ``parse_rows()`` turns that text
into rows and ``rows_text()`` back.  Lines the rows can't show (comments, typos) are kept as they
are.  The web admin has the same editor in ``web_admin/rule-editor.js``.
"""

from __future__ import annotations

import re
import tkinter as tk
from dataclasses import dataclass
from tkinter import ttk
from typing import Callable, Literal

from companion import BUTTON_ACTIONS, parse_mappings
from music import ACTION_OPTIONS, parse_rules
from scoring_events import RULE_EVENTS

Kind = Literal["companion", "music"]
EVENT_RE = re.compile(r"^[A-Za-z0-9_]+$")


@dataclass
class RuleRow:
    event: str
    action: str
    page: int = 1  # Companion button
    row: int = 0
    column: int = 0
    argument: str = ""  # music: playlist for play, 0-100 for volume

    def to_text(self, kind: Kind) -> str:
        if kind == "companion":
            location = f"{self.page}/{self.row}/{self.column}"
            return f"{self.event} = {location if self.action == 'press' else f'{self.action} {location}'}"
        return f"{self.event} = {self.action} {self.argument}".rstrip()


def parse_rows(kind: Kind, text: str) -> tuple[list[RuleRow], list[str]]:
    """The setting's text -> (rows, lines kept as they are: comments and lines that don't parse)."""
    rows: list[RuleRow] = []
    kept: list[str] = []
    for line in text.splitlines():
        if not line.strip():
            continue
        if kind == "companion":
            mappings, errors = parse_mappings(line)  # a comment after a mapping is dropped
            if errors or not mappings:
                kept.append(line)
                continue
            for event, locations in mappings.items():
                rows += [RuleRow(event, loc.action, loc.page, loc.row, loc.column) for loc in locations]
        else:
            rules, errors = parse_rules(line)
            if errors or not rules:
                kept.append(line)
                continue
            for event, actions in rules.items():
                rows += [RuleRow(event, action.action, argument=action.argument) for action in actions]
    return rows, kept


def rows_text(kind: Kind, rows: list[RuleRow], kept: list[str]) -> str:
    """Rows (and the kept lines, first) -> the setting's text.  Rows without a valid message are left out."""
    lines = kept + [r.to_text(kind) for r in rows if EVENT_RE.match(r.event)]
    return "\n".join(lines) + "\n" if lines else ""


class _RowWidgets:
    """The widgets of one row, with the variables they edit."""

    def __init__(self, editor: RuleEditor, row: RuleRow) -> None:
        self.frame: ttk.Frame = ttk.Frame(editor.rows_frame, padding=(0, 2))
        self.event_var: tk.StringVar = tk.StringVar(value=row.event)
        self.action_var: tk.StringVar = tk.StringVar(value=editor.action_label(row.action))
        self.page_var: tk.StringVar = tk.StringVar(value=str(row.page))
        self.row_var: tk.StringVar = tk.StringVar(value=str(row.row))
        self.column_var: tk.StringVar = tk.StringVar(value=str(row.column))
        self.argument_var: tk.StringVar = tk.StringVar(value=row.argument)
        self.volume_var: tk.StringVar = tk.StringVar(value=row.argument if row.argument.isdigit() else "60")
        self.playlist_combo: ttk.Combobox | None = None
        self.volume_box: ttk.Entry | None = None
        self.volume_label: ttk.Label | None = None


class RuleEditor(ttk.Frame):
    """Rows of (message dropdown -> action dropdown + what the action needs), scrolling, with an Add button."""

    def __init__(self, master: tk.Misc, kind: Kind, playlists: Callable[[], list[str]] | None = None,
                 seen_events: Callable[[], list[str]] | None = None, height: int = 150) -> None:
        super().__init__(master, padding=0)
        self.kind: Kind = kind
        self._playlists: Callable[[], list[str]] = playlists or (lambda: [])
        self._seen_events: Callable[[], list[str]] = seen_events or (lambda: [])
        self._kept: list[str] = []
        self._rows: list[_RowWidgets] = []
        self._event_width: int = 15 if kind == "companion" else 12
        self._action_width: int = 14 if kind == "companion" else 10
        if kind == "companion":
            self._actions: list[tuple[str, str]] = list(BUTTON_ACTIONS)
        else:
            self._actions = [(name, label) for name, (label, _) in ACTION_OPTIONS.items()]

        background = str(ttk.Style().lookup("TFrame", "background") or "")
        self._canvas: tk.Canvas = tk.Canvas(self, height=height, highlightthickness=0, borderwidth=0)
        if background:
            _ = self._canvas.configure(background=background)
        scrollbar = ttk.Scrollbar(self, orient=tk.VERTICAL, command=self._canvas.yview)  # pyright: ignore[reportUnknownArgumentType, reportUnknownMemberType]
        _ = self._canvas.configure(yscrollcommand=scrollbar.set)
        self._canvas.grid(row=0, column=0, sticky=tk.NSEW)
        scrollbar.grid(row=0, column=1, sticky=tk.NS)
        _ = self.columnconfigure(0, weight=1)
        self.rows_frame: ttk.Frame = ttk.Frame(self._canvas, padding=0)
        _ = self._canvas.create_window((0, 0), window=self.rows_frame, anchor=tk.NW)
        _ = self.rows_frame.bind("<Configure>", lambda _e: self._update_size())
        # Mouse wheel scrolling while the pointer is over the rows
        _ = self._canvas.bind("<Enter>", lambda _e: self._canvas.bind_all("<MouseWheel>", self._on_wheel))
        _ = self._canvas.bind("<Leave>", lambda _e: self._canvas.unbind_all("<MouseWheel>"))

        self._empty: ttk.Label = ttk.Label(self.rows_frame, foreground="gray",
                                           text="No buttons yet." if kind == "companion" else "No rules yet.")
        self._note: ttk.Label = ttk.Label(self, foreground="#d9a400", wraplength=420, justify=tk.LEFT)
        buttons = ttk.Frame(self, padding=0)
        buttons.grid(row=2, column=0, columnspan=2, sticky=tk.W, pady=(4, 0))
        ttk.Button(buttons, text="+ Add button" if kind == "companion" else "+ Add rule",
                   command=self.add_row).pack(side=tk.LEFT)
        self._show_empty()

    # ---- the setting's text

    def set_text(self, text: str) -> None:
        for row in self._rows:
            row.frame.destroy()
        self._rows = []
        rows, self._kept = parse_rows(self.kind, text)
        for row in rows:
            _ = self._add(row)
        unshown = [line.strip() for line in self._kept if not line.strip().startswith("#")]
        if unshown:
            plural = "s" if len(unshown) > 1 else ""
            _ = self._note.configure(text=f"{len(unshown)} line{plural} can't be shown here and are kept as they are "
                                     + "(edit matchbox_config.json, or use Edit as text in the web admin): " + " · ".join(unshown))
            self._note.grid(row=1, column=0, columnspan=2, sticky=tk.W, pady=(2, 0))
        else:
            self._note.grid_remove()
        self._show_empty()

    def get_text(self) -> str:
        return rows_text(self.kind, [self._row_value(r) for r in self._rows], self._kept)

    # ---- rows

    def add_row(self) -> None:
        last = self._row_value(self._rows[-1]) if self._rows else None
        if self.kind == "companion":
            row = RuleRow("", "press", last.page if last else 1, last.row if last else 0, last.column + 1 if last else 0)
        else:
            playlists = self._playlists()
            row = RuleRow("", "play" if playlists else "stop", argument=playlists[0] if playlists else "")
        widgets = self._add(row)
        self._show_empty()
        self.update_idletasks()
        self._canvas.yview_moveto(1.0)
        first = widgets.frame.winfo_children()[0]
        first.focus_set()

    def action_label(self, name: str) -> str:
        return next((label for action, label in self._actions if action == name), name)

    def _action_name(self, label: str) -> str:
        return next((action for action, text in self._actions if text == label), label)

    def _event_names(self) -> list[str]:
        names = [name for name, _ in RULE_EVENTS]
        return names + [name for name in self._seen_events() if name not in names]

    def _add(self, row: RuleRow) -> _RowWidgets:
        w = _RowWidgets(self, row)
        events = ttk.Combobox(w.frame, textvariable=w.event_var, width=self._event_width, values=self._event_names(),
                              postcommand=lambda: events.configure(values=self._event_names()))
        events.grid(row=0, column=0, padx=(0, 4))
        ttk.Label(w.frame, text="→").grid(row=0, column=1, padx=2)
        actions = ttk.Combobox(w.frame, textvariable=w.action_var, state="readonly", width=self._action_width,
                               values=[label for _, label in self._actions])
        actions.grid(row=0, column=2, padx=4)
        details = ttk.Frame(w.frame, padding=0)
        details.grid(row=0, column=3, sticky=tk.W)
        if self.kind == "companion":
            for i, (text, var) in enumerate((("Page", w.page_var), ("Row", w.row_var), ("Column", w.column_var))):
                ttk.Label(details, text=text).grid(row=0, column=2 * i, padx=(6, 3))
                ttk.Entry(details, textvariable=var, width=4).grid(row=0, column=2 * i + 1)
        else:
            w.playlist_combo = ttk.Combobox(details, textvariable=w.argument_var, state="readonly", width=11,
                                            postcommand=lambda: self._fill_playlists(w))
            w.volume_box = ttk.Entry(details, textvariable=w.volume_var, width=4)
            w.volume_label = ttk.Label(details, text="%")
            self._fill_playlists(w)
            _ = w.frame.columnconfigure(3, minsize=w.playlist_combo.winfo_reqwidth() + 8)  # line up the ✕ buttons
            _ = actions.bind("<<ComboboxSelected>>", lambda _e: self._action_changed(w))
            self._show_argument(w)
        ttk.Button(w.frame, text="✕", width=3, command=lambda: self._remove(w)).grid(row=0, column=4, padx=(6, 0))
        w.frame.pack(fill=tk.X, anchor=tk.W)
        self._rows.append(w)
        return w

    def _remove(self, w: _RowWidgets) -> None:
        w.frame.destroy()
        self._rows.remove(w)
        self._show_empty()

    def _fill_playlists(self, w: _RowWidgets) -> None:
        if w.playlist_combo is None:
            return
        names = self._playlists()
        current = w.argument_var.get()
        if current and current.casefold() not in (n.casefold() for n in names):
            names = names + [current]
        _ = w.playlist_combo.configure(values=names)

    def _action_changed(self, w: _RowWidgets) -> None:
        if self._action_name(w.action_var.get()) == "play" and not w.argument_var.get():
            playlists = self._playlists()
            if playlists:
                w.argument_var.set(playlists[0])
        self._show_argument(w)

    def _show_argument(self, w: _RowWidgets) -> None:
        if w.playlist_combo is None or w.volume_box is None or w.volume_label is None:
            return
        kind = ACTION_OPTIONS.get(self._action_name(w.action_var.get()), ("", ""))[1]
        w.playlist_combo.grid_remove()
        w.volume_box.grid_remove()
        w.volume_label.grid_remove()
        if kind == "playlist":
            w.playlist_combo.grid(row=0, column=0, padx=4)
        elif kind == "volume":
            w.volume_box.grid(row=0, column=0, padx=4)
            w.volume_label.grid(row=0, column=1)

    def _row_value(self, w: _RowWidgets) -> RuleRow:
        action = self._action_name(w.action_var.get())

        def number(var: tk.StringVar, low: int, default: int) -> int:
            try:
                return max(low, min(999, int(var.get())))
            except ValueError:
                return default

        argument = ""
        kind = ACTION_OPTIONS.get(action, ("", ""))[1]
        if kind == "playlist":
            argument = w.argument_var.get().strip()
        elif kind == "volume":
            try:
                argument = str(max(0, min(100, int(w.volume_var.get()))))
            except ValueError:
                argument = "60"
        return RuleRow(w.event_var.get().strip().upper(), action, number(w.page_var, 1, 1), number(w.row_var, 0, 0),
                       number(w.column_var, 0, 0), argument)

    def _show_empty(self) -> None:
        if self._rows:
            self._empty.pack_forget()
        else:
            self._empty.pack(anchor=tk.W, pady=4)

    def _on_wheel(self, event: tk.Event[tk.Misc]) -> None:
        if self.rows_frame.winfo_reqheight() > self._canvas.winfo_height():
            delta = event.delta if abs(event.delta) < 120 else event.delta // 120  # macOS: small steps; Windows: 120s
            self._canvas.yview_scroll(-delta, "units")

    def _update_size(self) -> None:
        _ = self._canvas.configure(scrollregion=self._canvas.bbox("all"), width=self.rows_frame.winfo_reqwidth())
