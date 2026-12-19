"""Achievements page: recent unlocks and progress for every game, across GOG, Steam and Xbox."""
from __future__ import annotations

from datetime import datetime

from PySide6.QtCore import QSize, Qt
from PySide6.QtWidgets import QHBoxLayout, QProgressBar, QVBoxLayout

from nebula.core import tasks
from nebula.integrations import base
from nebula.ui import theme
from nebula.ui.pages.base import Page, scroll_page
from nebula.ui.widgets.common import RemoteImage, Spinner, button, card, clear_layout, label

RECENT = 12


class AchievementsPage(Page):
    name = "Achievements"

    def __init__(self, services, ctl, window):
        super().__init__(services, ctl, window)
        lay = scroll_page(self)
        head = QHBoxLayout()
        head.addWidget(label("Achievements", "PageTitle"))
        self.total_lbl = label("", "Subtle")
        head.addWidget(self.total_lbl, 0, Qt.AlignmentFlag.AlignBottom)
        head.addStretch(1)
        self.spinner = Spinner(18)
        self.spinner.hide()
        head.addWidget(self.spinner)
        self.refresh_btn = button("Check for new", "refresh")
        self.refresh_btn.clicked.connect(lambda: self.refresh(force=True))
        head.addWidget(self.refresh_btn)
        lay.addLayout(head)
        lay.addWidget(label("Recently unlocked", "SectionTitle"))
        self.recent = QVBoxLayout()
        self.recent.setSpacing(6)
        lay.addLayout(self.recent)
        lay.addWidget(label("By game", "SectionTitle"))
        self.games = QVBoxLayout()
        self.games.setSpacing(6)
        lay.addLayout(self.games)
        lay.addStretch(1)
        self._loading = False

    def on_show(self, arg=None) -> None:
        self.render()
        self.refresh()

    # ---------------------------------------------------------------- data
    def _games(self):
        """Installed games whose platform can report achievements (GOG ones need not be installed)."""
        out = []
        for e in self.s.library.entries.values():
            for g in e.games:
                integ = self.s.integrations.get(g.source)
                if integ and integ.supports(base.ACHIEVEMENTS) and (g.installed or g.source == "gog") \
                        and integ.enabled() and integ.connected():
                    out.append((e, g))
        return out

    def refresh(self, force: bool = False) -> None:
        """Fetch what isn't cached (or everything, with force) for installed games, then redraw."""
        if self._loading:
            return
        uids = [g.uid for e, g in self._games() if g.installed and (force or self.s.achievements.cached(g.uid) is None)]
        if not uids:
            return
        self._loading = True
        self.spinner.start()
        self.refresh_btn.setEnabled(False)

        def work():
            for uid in uids:
                try:
                    self.s.achievements.fetch(uid, force=force)
                except Exception:  # noqa: BLE001 - one platform failing shouldn't hide the rest
                    pass

        tasks.run_async(work, on_done=lambda _r: self._done(), on_error=lambda _e: self._done())

    def _done(self) -> None:
        self._loading = False
        self.spinner.stop()
        self.refresh_btn.setEnabled(True)
        self.s.library.rebuild()
        self.render()

    # -------------------------------------------------------------- render
    def render(self) -> None:
        clear_layout(self.recent)
        clear_layout(self.games)
        rows, recent = [], []
        total_unlocked = total = 0
        for e, g in self._games():
            items = self.s.achievements.cached(g.uid)
            if not items:
                continue
            unlocked = [a for a in items if a.unlocked]
            total_unlocked += len(unlocked)
            total += len(items)
            last = max((a.unlocked_at for a in unlocked), default=0.0)
            rows.append((last, e, g, len(unlocked), len(items)))
            recent += [(a, e, g) for a in unlocked if a.unlocked_at]
        self.total_lbl.setText(f"  {total_unlocked} of {total} unlocked" if total else "")
        recent.sort(key=lambda r: r[0].unlocked_at, reverse=True)
        if not recent:
            self.recent.addWidget(label("Nothing yet. Achievements you unlock show up here.", "Faint"))
        for a, e, g in recent[:RECENT]:
            self.recent.addWidget(self._achievement_row(a, e, g))
        rows.sort(key=lambda r: (r[0], r[3]), reverse=True)
        if not rows:
            self.games.addWidget(label(
                "No achievements yet. Sign in to GOG, add a Steam Web API key, or install Xbox games with "
                "Xodus Nexus K, then press Check for new.", "Faint", wrap=True))
        for _last, e, g, got, of in rows:
            self.games.addWidget(self._game_row(e, g, got, of))

    def _open(self, e) -> None:
        self.win.navigate("game", e.key)
        page = self.win.pages.get("game")
        if page is not None:
            page.tabs.setCurrentIndex(1)  # the Achievements tab

    def _achievement_row(self, a, e, g):
        row = card()
        rl = QHBoxLayout(row)
        rl.setContentsMargins(10, 8, 14, 8)
        img = RemoteImage(QSize(44, 44), radius=6)
        img.set_source([a.icon], a.name)
        rl.addWidget(img)
        col = QVBoxLayout()
        col.setSpacing(2)
        name = label(a.name)
        name.setStyleSheet("font-weight:600;")
        col.addWidget(name)
        col.addWidget(label(f"{e.title}  ·  {a.description}" if a.description else e.title, "Faint", wrap=True))
        rl.addLayout(col, 1)
        rl.addWidget(label(datetime.fromtimestamp(a.unlocked_at).strftime("%d %b %Y"), "Success"), 0,
                     Qt.AlignmentFlag.AlignRight)
        row.setCursor(Qt.CursorShape.PointingHandCursor)
        row.mousePressEvent = lambda _ev, e=e: self._open(e)
        return row

    def _game_row(self, e, g, got: int, of: int):
        row = card()
        rl = QHBoxLayout(row)
        rl.setContentsMargins(10, 8, 14, 8)
        img = RemoteImage(QSize(40, 54), radius=4)
        img.set_source([g.cover] if g.cover else [], e.title)
        rl.addWidget(img)
        col = QVBoxLayout()
        col.setSpacing(4)
        top = QHBoxLayout()
        title = label(e.title)
        title.setStyleSheet("font-weight:600;")
        top.addWidget(title, 1)
        platform = self.s.integrations.get(g.source)
        top.addWidget(label(f"{platform.name if platform else g.source}  ·  {got} / {of}", "Faint"))
        col.addLayout(top)
        bar = QProgressBar()
        bar.setRange(0, max(1, of))
        bar.setValue(got)
        bar.setTextVisible(False)
        bar.setFixedHeight(6)
        bar.setStyleSheet(f"QProgressBar {{ background: {theme.SURFACE2}; border: none; border-radius: 3px; }}"
                          f"QProgressBar::chunk {{ background: {theme.ACCENT}; border-radius: 3px; }}")
        col.addWidget(bar)
        rl.addLayout(col, 1)
        row.setCursor(Qt.CursorShape.PointingHandCursor)
        row.mousePressEvent = lambda _ev, e=e: self._open(e)
        return row
