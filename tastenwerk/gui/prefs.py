"""Einstellungen."""

from __future__ import annotations

import subprocess
import threading

import gi

gi.require_version("Gtk", "4.0")
gi.require_version("Adw", "1")
from gi.repository import Adw, Gio, GLib, Gtk  # noqa: E402

from .. import control  # noqa: E402
from ..i18n import tr, trn  # noqa: E402


def _string_list(labels):
    return Gtk.StringList.new(list(labels))


MODELS = [("haiku", tr("Schnell"), tr("Haiku – Antwort in wenigen Sekunden")),
          ("sonnet", tr("Ausgewogen"), tr("Sonnet – bessere Formulierungen, etwas langsamer")),
          ("opus", tr("Gründlich"), tr("Opus – beste Qualität, am langsamsten"))]


class Preferences(Adw.PreferencesDialog):
    def __init__(self, window):
        super().__init__(title=tr("Einstellungen"), search_enabled=False)
        self.win = window
        self.store = window.store
        s = self.store.settings

        # ---------------- Allgemein ----------------
        page = Adw.PreferencesPage(title=tr("Allgemein"), icon_name="preferences-system-symbolic")
        g = Adw.PreferencesGroup(title=tr("Hintergrunddienst"),
                                 description=tr("Der Dienst reagiert auf deine Kürzel – auch wenn dieses Fenster geschlossen ist."))
        self.autostart = Adw.SwitchRow(title=tr("Beim Anmelden starten"), active=control.autostart_enabled())
        self.autostart.connect("notify::active", lambda r, *_: (control.set_autostart(r.get_active()),
                                                                 window.toast(tr("Autostart an") if r.get_active() else tr("Autostart aus"))))
        g.add(self.autostart)
        from ..tray import available as tray_available
        tray_sub = (tr("Mit Menü: Zwischenablage, Pausieren, Oberfläche öffnen, Beenden") if tray_available() else
                    tr("Benötigt das Paket gir1.2-ayatanaappindicator3-0.1"))
        self._switch(g, tr("Symbol in der oberen Leiste"), tray_sub, "tray", s, default=True)
        log = Adw.ActionRow(title=tr("Protokoll"), subtitle=tr("Was der Dienst zuletzt getan hat"), activatable=True)
        log.add_suffix(Gtk.Image(icon_name="go-next-symbolic"))
        log.connect("activated", lambda *_: self._open(control.LOG_FILE))
        g.add(log)
        page.add(g)

        from ..i18n import LANGUAGES, system_language
        langs = list(LANGUAGES)
        names = [tr("Automatisch ({lang})").format(lang=LANGUAGES.get(system_language(), system_language()))
                 if k == "auto" else v for k, v in LANGUAGES.items()]
        lang = Adw.ComboRow(title=tr("Sprache"), subtitle=tr("Wirkt nach dem Neuöffnen der Oberfläche"),
                            model=_string_list(names))
        cur = s.get("language", "auto")
        lang.set_selected(langs.index(cur) if cur in langs else 0)

        def lang_changed(r, *_):
            self.store.set_setting("language", langs[r.get_selected()])
            if control.running_pid():
                control.stop()
                control.start()
            window.toast(tr("Sprache geändert – bitte Tastenwerk schließen und neu öffnen"))
        lang.connect("notify::selected", lang_changed)
        g.add(lang)

        g = Adw.PreferencesGroup(title=tr("Verhalten"))
        self._switch(g, tr("Benachrichtigungen"), tr("Beim Start, bei Fehlern und während Claude arbeitet"), "notify", s)
        self._switch(g, tr("Groß-/Kleinschreibung bei Tastenfolgen beachten"),
                     tr("Aus: „##Mail“ und „##mail“ lösen beide aus"), "abbreviation_case_sensitive", s)
        self._switch(g, tr("Zwischenablage wiederherstellen"),
                     tr("Nach dem Einfügen von Text den vorherigen Inhalt zurückholen"), "restore_clipboard", s)
        spin = Adw.SpinRow.new_with_range(1, 40, 1)
        spin.set_title(tr("Tipp-Geschwindigkeit"))
        spin.set_subtitle(tr("Millisekunden pro Zeichen – höher, falls Programme Zeichen verschlucken"))
        spin.set_value(int(s.get("type_delay_ms", 6)))
        spin.connect("notify::value", lambda r, *_: self.store.set_setting("type_delay_ms", int(r.get_value())))
        g.add(spin)
        page.add(g)

        g = Adw.PreferencesGroup(title=tr("Dateien"))
        cfg = Adw.ActionRow(title=tr("Konfigurationsordner"), subtitle=GLib.markup_escape_text(str(self.store.path.parent)),
                            activatable=True)
        cfg.add_suffix(Gtk.Image(icon_name="folder-open-symbolic"))
        cfg.connect("activated", lambda *_: self._open(self.store.path.parent))
        g.add(cfg)
        page.add(g)
        self.add(page)

        # ---------------- Zwischenablage ----------------
        self.clip_page = self._clipboard_page(s)
        self.add(self.clip_page)

        # ---------------- Claude ----------------
        page = Adw.PreferencesPage(title="Claude", icon_name="starred-symbolic")
        g = Adw.PreferencesGroup(title=tr("Verbindung"),
                                 description=tr("Text-Umformungen laufen über das Claude-Code-Programm mit deinem Abo – ohne API-Schlüssel."))
        self.status = Adw.ActionRow(title=tr("Prüfe …"))
        self.status_icon = Gtk.Image(icon_name="content-loading-symbolic")
        self.status.add_prefix(self.status_icon)
        self.login = Gtk.Button(label=tr("Anmelden"), valign=Gtk.Align.CENTER, visible=False)
        self.login.connect("clicked", self._login)
        self.status.add_suffix(self.login)
        g.add(self.status)
        page.add(g)

        g = Adw.PreferencesGroup(title=tr("Modell"))
        ai = s.get("ai") or {}
        cur = str(ai.get("model") or "haiku").lower()
        self.model = Adw.ComboRow(title=tr("Qualität"), model=Gtk.StringList.new([m[1] for m in MODELS]))
        idx = next((i for i, m in enumerate(MODELS) if m[0] in cur), 0)
        self.model.set_selected(idx)
        self.model.set_subtitle(MODELS[idx][2])

        def model_changed(r, *_):
            m = MODELS[r.get_selected()]
            r.set_subtitle(m[2])
            self.store.set_setting("model", m[0], sub="ai")
        self.model.connect("notify::selected", model_changed)
        g.add(self.model)
        adv = Adw.ExpanderRow(title=tr("Erweitert"))
        cmd = Adw.EntryRow(title=tr("Programm"), text=str(ai.get("command", "claude")), show_apply_button=True)
        cmd.connect("apply", lambda r: (self.store.set_setting("command", r.get_text().strip() or "claude", sub="ai"),
                                        self._check_claude()))
        adv.add_row(cmd)
        to = Adw.SpinRow.new_with_range(10, 600, 10)
        to.set_title(tr("Zeitlimit (Sekunden)"))
        to.set_value(int(ai.get("timeout", 120)))
        to.connect("notify::value", lambda r, *_: self.store.set_setting("timeout", int(r.get_value()), sub="ai"))
        adv.add_row(to)
        g.add(adv)
        page.add(g)

        g = Adw.PreferencesGroup(title=tr("Regeln mit Claude einrichten (MCP)"),
                                 description=tr("Betrifft Claude Code, wenn Tastenwerk dort mit „tastenwerk mcp --install“ "
                                             "eingetragen ist. Regeln, die Befehle ausführen können, legt Claude nur "
                                             "ausgeschaltet an."))
        self._switch(g, tr("Claude darf Regeln lesen und ändern"),
                     tr("Aus: Der MCP-Server lehnt sofort jeden Zugriff ab"), "mcp", s, default=True)
        page.add(g)
        self.add(page)
        self._check_claude()

    def _clipboard_page(self, s):
        from ..clipboard_defaults import DEFAULTS
        c = {**DEFAULTS, **(s.get("clipboard") or {})}
        page = Adw.PreferencesPage(title=tr("Zwischenablage"), icon_name="edit-paste-symbolic")

        g = Adw.PreferencesGroup(title=tr("Verlauf"),
                                 description=tr("Merkt sich, was du kopierst. Abrufen über eine Regel mit der "
                                             "Aktion „Zwischenablage-Verlauf“ – z. B. Super+Shift+V."))
        def sw(title, subtitle, key):
            row = Adw.SwitchRow(title=title, subtitle=subtitle, active=bool(c.get(key)))
            row.connect("notify::active", lambda r, *_: self.store.set_setting(key, r.get_active(), sub="clipboard"))
            g.add(row)
        sw(tr("Verlauf mitschreiben"), tr("Aus: Es wird nichts mehr gespeichert, der bisherige Verlauf bleibt"), "history")
        sw(tr("Bilder merken"), tr("Kopierte Bilder und Bildschirmfotos"), "images")
        sw(tr("Eingefügtes nach oben"), tr("Ein eingefügter Eintrag rückt an die Spitze"), "move_to_top")
        self.storage = Adw.ComboRow(title=tr("Speicherort"),
                                    model=_string_list([tr("Festplatte"), tr("Arbeitsspeicher")]))
        self.storage.set_selected(1 if c.get("storage") == "memory" else 0)
        self.storage.connect("notify::selected", self._storage_changed)
        g.add(self.storage)
        self._storage_hint()
        from ..clipboard_defaults import CLEAR_SCOPES, keep_hours
        keep = [(1, tr("1 Stunde")), (4, tr("4 Stunden")), (8, tr("8 Stunden")), (24, tr("1 Tag")), (72, tr("3 Tage")),
                (168, tr("1 Woche")), (336, tr("2 Wochen")), (720, tr("30 Tage")), (2160, tr("90 Tage")), (8760, tr("1 Jahr")),
                (0, tr("Unbegrenzt"))]
        cur = keep_hours(c)
        if not any(abs(h - cur) < 0.01 for h, _ in keep):
            keep.insert(0, (cur, tr("{n} Stunden").format(n=f"{cur:g}")))
        days = Adw.ComboRow(title=tr("Aufbewahren"), subtitle=tr("Ältere Einträge verschwinden automatisch · Angeheftetes bleibt immer"),
                            model=_string_list([t for _, t in keep]))
        days.set_selected(next(i for i, (h, _) in enumerate(keep) if abs(h - cur) < 0.01))
        days.connect("notify::selected",
                     lambda r, *_: self.store.set_setting("keep_hours", keep[r.get_selected()][0], sub="clipboard"))
        g.add(days)
        mx = Adw.SpinRow.new_with_range(20, 5000, 10)
        mx.set_title(tr("Höchstens Einträge"))
        mx.set_value(int(c.get("max_items") or 300))
        mx.connect("notify::value", lambda r, *_: self.store.set_setting("max_items", int(r.get_value()), sub="clipboard"))
        g.add(mx)
        page.add(g)

        g = Adw.PreferencesGroup(title=tr("Zwischenablage automatisch leeren"),
                                 description=tr("Nach der eingestellten Zeit lässt sich die letzte Kopie nicht mehr einfügen. "
                                             "„Nur Passwörter“ meint Kopien aus den Programmen unten und als Passwort "
                                             "markierte Inhalte. Kopierst du vorher etwas Neues, beginnt die Zeit neu."))
        scopes = list(CLEAR_SCOPES)
        scope = Adw.ComboRow(title=tr("Leeren"), model=_string_list(list(CLEAR_SCOPES.values())))
        scope.set_selected(scopes.index(c.get("clear_scope", "never")) if c.get("clear_scope") in scopes else 0)
        after = Adw.SpinRow.new_with_range(5, 3600, 5)
        after.set_title(tr("Nach (Sekunden)"))
        after.set_value(int(c.get("clear_after") or 60))

        def upd_after_hint(*_):
            v = int(after.get_value())
            after.set_subtitle(tr("= {m} Min. {s} s").format(m=v // 60, s=v % 60) if v >= 60 and v % 60 else
                               (tr("= {m} Min.").format(m=v // 60) if v >= 60 else ""))
            after.set_sensitive(scope.get_selected() != 0)
        scope.connect("notify::selected", lambda r, *_: (self.store.set_setting("clear_scope", scopes[r.get_selected()],
                                                                                  sub="clipboard"), upd_after_hint()))
        after.connect("notify::value", lambda r, *_: (self.store.set_setting("clear_after", int(r.get_value()),
                                                                               sub="clipboard"), upd_after_hint()))
        upd_after_hint()
        g.add(scope)
        g.add(after)
        page.add(g)

        g = Adw.PreferencesGroup(title=tr("Nicht mitschreiben aus"),
                                 description=tr("Kopien aus diesen Programmen landen nie im Verlauf und gelten als Passwörter – "
                                             "gedacht für Passwort-Manager."))
        add = Gtk.Button(icon_name="list-add-symbolic", css_classes=["flat"], valign=Gtk.Align.CENTER,
                         tooltip_text=tr("Programm hinzufügen"))
        g.set_header_suffix(add)
        self._excl_group = g
        self._excl_rows = []
        self._excl = list(c.get("exclude_apps") or [])
        add.connect("clicked", self._add_exclusion)
        self._fill_exclusions()
        page.add(g)

        g = Adw.PreferencesGroup(title=tr("Gespeicherte Einträge"))
        self.clip_stats = Adw.ActionRow(title="", subtitle=tr("Liegt nur auf diesem Rechner, nur für dich lesbar"))
        clear = Gtk.Button(label=tr("Leeren"), valign=Gtk.Align.CENTER, css_classes=["destructive-action"])
        clear.connect("clicked", self._clear_clipboard)
        self.clip_stats.add_suffix(clear)
        g.add(self.clip_stats)
        page.add(g)
        self._update_clip_stats()
        return page

    def _storage_hint(self):
        self.storage.set_subtitle(tr("Verlauf verschwindet beim Abmelden oder Neustart, auch Angeheftetes")
                                  if self.storage.get_selected() == 1 else
                                  tr("Verlauf bleibt nach einem Neustart erhalten, unverschlüsselt"))

    def _storage_changed(self, row, *_):
        memory = row.get_selected() == 1
        if memory == ((self.store.settings.get("clipboard") or {}).get("storage") == "memory"):
            return   # Auswahl nach „Abbrechen“ zurückgesetzt

        def apply():
            self.store.set_setting("storage", "memory" if memory else "disk", sub="clipboard")
            self._storage_hint()
        if not memory or not control.clipboard_stats()[0]:
            return apply()
        d = Adw.AlertDialog(heading=tr("Verlauf in den Arbeitsspeicher verschieben?"),
                            body=tr("Der bisherige Verlauf wird von der Festplatte gelöscht. Beim nächsten Abmelden oder "
                                    "Neustart ist er weg, auch die angehefteten Einträge."))
        d.add_response("cancel", tr("Abbrechen"))
        d.add_response("move", tr("Verschieben"))
        d.set_response_appearance("move", Adw.ResponseAppearance.DESTRUCTIVE)
        d.connect("response", lambda _d, r: apply() if r == "move" else row.set_selected(0))
        d.present(self)

    def _update_clip_stats(self):
        n, pinned = control.clipboard_stats()
        t = trn("{n} Eintrag", "{n} Einträge", n).format(n=n)
        if pinned:
            t += tr(", davon {n} angeheftet").format(n=pinned)
        self.clip_stats.set_title(t)

    def _fill_exclusions(self):
        from .widgets import AppCatalog, app_image
        for r in self._excl_rows:
            self._excl_group.remove(r)
        self._excl_rows = []
        cat = AppCatalog.get()
        for wm in self._excl:
            row = Adw.ActionRow(title=GLib.markup_escape_text(cat.name(wm)), subtitle=GLib.markup_escape_text(wm))
            row.add_prefix(app_image(wm, 24))
            rm = Gtk.Button(icon_name="user-trash-symbolic", css_classes=["flat"], valign=Gtk.Align.CENTER,
                            tooltip_text=tr("Entfernen"))
            rm.connect("clicked", lambda _b, w=wm: self._set_exclusions([x for x in self._excl if x != w]))
            row.add_suffix(rm)
            self._excl_group.add(row)
            self._excl_rows.append(row)

    def _set_exclusions(self, lst):
        self._excl = lst
        self.store.set_setting("exclude_apps", lst, sub="clipboard")
        self._fill_exclusions()

    def _add_exclusion(self, *_):
        from .widgets import AppPicker
        AppPicker(lambda wm: wm and self._set_exclusions(self._excl + [wm]), exclude=self._excl).present(self)

    def _clear_clipboard(self, *_):
        d = Adw.AlertDialog(heading=tr("Verlauf leeren?"),
                            body=tr("Alle Einträge außer den angehefteten werden gelöscht. Das lässt sich nicht rückgängig machen."))
        d.add_response("cancel", tr("Abbrechen"))
        d.add_response("clear", tr("Leeren"))
        d.set_response_appearance("clear", Adw.ResponseAppearance.DESTRUCTIVE)

        def done(_d, resp):
            if resp == "clear":
                n = control.clipboard_clear()
                self._update_clip_stats()
                self.win.toast(trn("{n} Eintrag gelöscht", "{n} Einträge gelöscht", n).format(n=n))
        d.connect("response", done)
        d.present(self)

    def _switch(self, group, title, subtitle, key, s, default=False):
        row = Adw.SwitchRow(title=title, subtitle=subtitle, active=bool(s.get(key, default)))
        row.connect("notify::active", lambda r, *_: self.store.set_setting(key, r.get_active()))
        group.add(row)

    def _open(self, path):
        if path.suffix and not path.exists():  # Protokoll gibt es erst nach dem ersten Start
            path.parent.mkdir(parents=True, exist_ok=True)
            path.touch()
        Gio.AppInfo.launch_default_for_uri(path.as_uri(), None)

    def _check_claude(self):
        cmd = (self.store.settings.get("ai") or {}).get("command", "claude")

        def work():
            st = control.claude_status(cmd)
            GLib.idle_add(self._show_status, st)
        threading.Thread(target=work, daemon=True).start()

    def _show_status(self, st):
        if not st["found"]:
            self.status.set_title(tr("Claude Code ist nicht installiert"))
            self.status.set_subtitle(tr("Im Terminal: curl -fsSL https://claude.ai/install.sh | bash"))
            self.status_icon.set_from_icon_name("dialog-warning-symbolic")
            self.status_icon.add_css_class("warning")
            self.login.set_visible(False)
        elif st["logged_in"]:
            self.status.set_title(tr("Verbunden"))
            via = tr("über dein Claude-Abo") if st.get("method") == "claude.ai" else tr("über {method}").format(method=st.get('method'))
            self.status.set_subtitle(tr("Angemeldet {via}").format(via=via))
            self.status_icon.set_from_icon_name("emblem-ok-symbolic")
            self.status_icon.add_css_class("success")
            self.login.set_visible(False)
        else:
            self.status.set_title(tr("Nicht angemeldet"))
            self.status.set_subtitle(tr("Einmal mit deinem Claude-Konto anmelden"))
            self.status_icon.set_from_icon_name("dialog-warning-symbolic")
            self.status_icon.add_css_class("warning")
            self.login.set_visible(True)
        return False

    def _login(self, *_):
        st = control.claude_status((self.store.settings.get("ai") or {}).get("command", "claude"))
        exe = st.get("path") or "claude"
        for term in (["gnome-terminal", "--"], ["kgx", "-e"], ["x-terminal-emulator", "-e"]):
            try:
                subprocess.Popen(term + [exe, "auth", "login"], start_new_session=True)
                break
            except FileNotFoundError:
                continue
        GLib.timeout_add_seconds(5, lambda: (self._check_claude(), False)[1])
