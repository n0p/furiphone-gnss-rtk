#!/usr/bin/env python3
"""gnssrtk - app gráfica de configuración GNSS/RTK para FuriPhone."""
import json
import os
import socket
import sys
import threading
import time

import gi

gi.require_version("Gtk", "4.0")
gi.require_version("Adw", "1")
from gi.repository import Adw, GLib, Gtk, Gdk  # noqa: E402

SOCK = "/run/gnssrtk.sock"

CSS = """
.statusdot { border-radius: 6px; min-width: 12px; min-height: 12px; }
.dot-off { background: #9a9996; }
.dot-on { background: #2ec27e; }
.dot-warn { background: #e5a50a; }
.dot-rtk { background: #3584e4; }
.mono { font-family: monospace; }
.big { font-size: 22px; font-weight: bold; }
.dim { opacity: 0.65; }
.card { border-radius: 14px; }
.badge { border-radius: 8px; padding: 2px 8px; }
.badge-ok { background: alpha(#2ec27e, 0.2); }
.badge-off { background: alpha(#9a9996, 0.2); }
"""


def rpc(req):
    try:
        s = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        s.settimeout(2.0)
        s.connect(SOCK)
        s.sendall((json.dumps(req) + "\n").encode())
        data = b""
        while not data.endswith(b"\n"):
            chunk = s.recv(65536)
            if not chunk:
                break
            data += chunk
        s.close()
        return json.loads(data.decode())
    except Exception as e:
        return {"ok": False, "error": str(e)}


class Poller(threading.Thread):
    def __init__(self):
        super().__init__(daemon=True)
        self.snap = {}
        self.config = {}
        self.online = False

    def run(self):
        while True:
            r = rpc({"cmd": "status"})
            if r.get("ok"):
                self.snap = r["state"]
                self.config = r["config"]
                self.online = True
            else:
                self.online = False
            time.sleep(1.0)


POLL = Poller()

CONST = {0: "GPS", 1: "SBAS", 2: "GAL", 3: "BDS", 4: "QZSS", 5: "GLO", 6: "IRN"}


def status_pill(text, cls="dot-off"):
    box = Gtk.Box(spacing=6)
    dot = Gtk.Box()
    dot.add_css_class("statusdot")
    dot.add_css_class(cls)
    box.append(dot)
    lbl = Gtk.Label(label=text)
    box.append(lbl)
    return box, lbl, dot


class Window(Adw.ApplicationWindow):
    def __init__(self, app):
        super().__init__(application=app, title="GNSS/RTK")
        self.set_default_size(420, 880)

        prov = Gtk.CssProvider()
        prov.load_from_data(CSS.encode())
        Gtk.StyleContext.add_provider_for_display(
            Gdk.Display.get_default(), prov,
            Gtk.STYLE_PROVIDER_PRIORITY_APPLICATION)

        self.poller = POLL
        self.poller.start()
        self._updating = False

        # ---- estado común (arriba)
        head = Adw.HeaderBar()
        self.gps_pill, self.gps_lbl, self.gps_dot = status_pill("GPS")
        self.fix_lbl = Gtk.Label(label="sin fix")
        self.fix_lbl.add_css_class("dim")
        self.sat_lbl = Gtk.Label(label="0 sats")
        self.sat_lbl.add_css_class("dim")
        hb = Gtk.Box(spacing=10)
        hb.append(self.gps_pill)
        hb.append(self.fix_lbl)
        hb.append(self.sat_lbl)
        head.set_title_widget(hb)

        self.stack = Adw.ViewStack()
        self.stack.set_vexpand(True)
        switcher = Adw.ViewSwitcher(stack=self.stack)
        switcher.set_policy(Adw.ViewSwitcherPolicy.WIDE)

        bar = Gtk.Box()
        bar.set_halign(Gtk.Align.CENTER)
        bar.set_margin_top(6)
        bar.set_margin_bottom(6)
        bar.append(switcher)

        body = Gtk.Box(orientation=Gtk.Orientation.VERTICAL)
        body.append(bar)
        body.append(self.stack)

        tv = Adw.ToolbarView()
        tv.add_top_bar(head)
        tv.set_content(body)
        self.set_content(tv)

        self.stack.add_titled(self.page_main(), "main", "Inicio")
        self.stack.add_titled(self.page_log(), "log", "Log")
        self.stack.add_titled(self.page_sats(), "sats", "Sats")
        self.stack.add_titled(self.page_rtk(), "rtk", "RTK")
        self.stack.add_titled(self.page_conf(), "conf", "Conf")

        tab = os.environ.get("GNSSRTK_TAB", "main")
        if tab:
            self.stack.set_visible_child_name(tab)

        GLib.timeout_add(1000, self.refresh)

    # ---------------------------------------------------------- helpers
    def card(self, title=None):
        c = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=10)
        c.set_margin_top(12)
        c.set_margin_bottom(12)
        c.set_margin_start(12)
        c.set_margin_end(12)
        c.add_css_class("card")
        if title:
            l = Gtk.Label(label=title)
            l.set_halign(Gtk.Align.START)
            l.add_css_class("heading")
            c.append(l)
        return c

    def row(self, title, widget=None, subtitle=None):
        b = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
        t = Gtk.Box(orientation=Gtk.Orientation.VERTICAL)
        t.set_hexpand(True)
        tl = Gtk.Label(label=title, xalign=0)
        tl.set_wrap(True)
        t.append(tl)
        if subtitle:
            s = Gtk.Label(label=subtitle, xalign=0)
            s.set_wrap(True)
            s.set_max_width_chars(30)
            s.add_css_class("dim")
            s.add_css_class("caption")
            t.append(s)
        b.append(t)
        if widget is not None:
            widget.set_hexpand(True)
            widget.set_halign(Gtk.Align.END)
            b.append(widget)
        return b

    def page(self, content):
        sc = Gtk.ScrolledWindow()
        sc.set_policy(Gtk.PolicyType.NEVER, Gtk.PolicyType.AUTOMATIC)
        sc.set_vexpand(True)
        clamp = Adw.Clamp(maximum_size=620, tightening_threshold=400)
        clamp.set_child(content)
        sc.set_child(clamp)
        return sc

    # ---------------------------------------------------------- principal
    def page_main(self):
        v = Gtk.Box(orientation=Gtk.Orientation.VERTICAL)
        v.set_valign(Gtk.Align.START)
        c = self.card("Receptor")
        self.gps_switch = Gtk.Switch()
        self.gps_switch.connect("notify::active", self.on_gps_toggle)
        c.append(self.row("GNSS encendido", self.gps_switch,
                          "Arranca el motor MTK y las medidas crudas"))
        self.state_lbl = Gtk.Label(label="detenido", xalign=0)
        self.state_lbl.add_css_class("dim")
        c.append(self.state_lbl)
        v.append(c)

        f = self.card("Posición")
        self.pos_lbl = Gtk.Label(label="—")
        self.pos_lbl.add_css_class("big")
        self.pos_lbl.add_css_class("mono")
        self.pos_lbl.set_wrap(True)
        f.append(self.pos_lbl)
        self.pos_sub = Gtk.Label(label="", xalign=0)
        self.pos_sub.add_css_class("dim")
        f.append(self.pos_sub)
        grid = Gtk.Grid(column_spacing=18, row_spacing=6)
        self.f_alt = Gtk.Label(label="—")
        self.f_acc = Gtk.Label(label="—")
        self.f_spd = Gtk.Label(label="—")
        self.f_time = Gtk.Label(label="—")
        for i, (k, w) in enumerate((("Altura", self.f_alt), ("Precisión", self.f_acc),
                                    ("Velocidad", self.f_spd), ("UTC", self.f_time))):
            l = Gtk.Label(label=k, xalign=0)
            l.add_css_class("dim")
            grid.attach(l, 0, i, 1, 1)
            w.set_xalign(0)
            w.add_css_class("mono")
            grid.attach(w, 1, i, 1, 1)
        f.append(grid)
        v.append(f)

        s = self.card("Servicios")
        self.svc_lbl = Gtk.Label(label="—", xalign=0)
        self.svc_lbl.add_css_class("mono")
        self.svc_lbl.set_wrap(True)
        s.append(self.svc_lbl)
        v.append(s)
        return self.page(v)

    def on_gps_toggle(self, sw, _p):
        if self._updating:
            return
        rpc({"cmd": "gps_start" if sw.get_active() else "gps_stop"})

    # ---------------------------------------------------------- log
    def page_log(self):
        v = Gtk.Box(orientation=Gtk.Orientation.VERTICAL)
        c = self.card("Formatos")
        self.sw_raw = Gtk.Switch()
        self.sw_rinex = Gtk.Switch()
        self.sw_csv = Gtk.Switch()
        self.sw_nmea = Gtk.Switch()
        for w, k in ((self.sw_raw, "raw"), (self.sw_rinex, "rinex"),
                     (self.sw_csv, "csv"), (self.sw_nmea, "nmea")):
            w.connect("notify::active", self.on_log_opt, k)
            c.append(self.row({"raw": "Raw (JSON por época)",
                               "rinex": "RINEX OBS 3.04",
                               "csv": "Posición CSV",
                               "nmea": "Posición NMEA"}[k], w))
        v.append(c)

        d = self.card("Carpeta de logs")
        self.dir_entry = Gtk.Entry()
        self.dir_entry.set_hexpand(True)
        self.dir_entry.connect("activate", self.on_dir_set)
        btn = Gtk.Button(label="Elegir")
        btn.connect("clicked", self.on_dir_pick)
        h = Gtk.Box(spacing=6)
        h.append(self.dir_entry)
        h.append(btn)
        d.append(h)
        v.append(d)

        a = self.card("Grabación")
        self.log_btn = Gtk.Button(label="Iniciar log")
        self.log_btn.add_css_class("suggested-action")
        self.log_btn.connect("clicked", self.on_log_toggle)
        a.append(self.log_btn)
        self.log_lbl = Gtk.Label(label="", xalign=0)
        self.log_lbl.add_css_class("mono")
        self.log_lbl.add_css_class("dim")
        self.log_lbl.set_wrap(True)
        a.append(self.log_lbl)
        v.append(a)

        r = self.card("Sesiones recientes")
        self.logs_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=6)
        r.append(self.logs_box)
        v.append(r)
        return self.page(v)

    def on_log_opt(self, sw, _p, key):
        if self._updating:
            return
        rpc({"cmd": "config_set", "config": {"log": {key: sw.get_active()}}})

    def on_dir_set(self, entry):
        rpc({"cmd": "config_set", "config": {"log": {"dir": entry.get_text()}}})

    def on_dir_pick(self, _b):
        dlg = Gtk.FileDialog()
        dlg.set_title("Carpeta de logs")

        def done(d, res):
            try:
                f = d.select_folder_finish(res)
                if f:
                    p = f.get_path()
                    self.dir_entry.set_text(p)
                    rpc({"cmd": "config_set", "config": {"log": {"dir": p}}})
            except Exception:
                pass

        dlg.select_folder(self, None, done)

    def on_log_toggle(self, _b):
        active = self.poll_snapshot_log()
        rpc({"cmd": "log_stop" if active else "log_start"})

    def poll_snapshot_log(self):
        s = self.poller.snap.get("log") or {}
        return bool(s.get("active"))

    # ---------------------------------------------------------- satélites
    def page_sats(self):
        v = Gtk.Box(orientation=Gtk.Orientation.VERTICAL)
        self.sats_list = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=4)
        self.sats_list.set_margin_top(12)
        self.sats_list.set_margin_bottom(12)
        self.sats_list.set_margin_start(12)
        self.sats_list.set_margin_end(12)
        v.append(self.sats_list)
        return self.page(v)

    def rebuild_logs(self, logs):
        while self.logs_box.get_first_child():
            self.logs_box.remove(self.logs_box.get_first_child())
        if not logs:
            l = Gtk.Label(label="sin sesiones", xalign=0)
            l.add_css_class("dim")
            self.logs_box.append(l)
            return
        for it in logs[:8]:
            b = Gtk.Box(orientation=Gtk.Orientation.VERTICAL)
            t = Gtk.Label(label=it["name"], xalign=0)
            t.add_css_class("mono")
            b.append(t)
            d = Gtk.Label(label=" · ".join(it["files"]), xalign=0)
            d.add_css_class("dim")
            d.add_css_class("caption")
            d.set_wrap(True)
            b.append(d)
            self.logs_box.append(b)

    def rebuild_sats(self, sats):
        while self.sats_list.get_first_child():
            self.sats_list.remove(self.sats_list.get_first_child())
        if not sats:
            l = Gtk.Label(label="sin medidas")
            l.add_css_class("dim")
            self.sats_list.append(l)
            return
        for s in sats:
            b = Gtk.Box(spacing=10)
            name = Gtk.Label(label=f"{CONST.get(s['sys'], '?')} {s['id']:>2d}")
            name.set_width_chars(8)
            name.add_css_class("mono")
            b.append(name)
            lock = Gtk.Label(label=s.get("lock", "-"))
            lock.set_width_chars(3)
            b.append(lock)
            bar = Gtk.LevelBar()
            bar.set_min_value(0)
            bar.set_max_value(55)
            bar.set_value(min(s["cn0"], 55))
            bar.set_hexpand(True)
            b.append(bar)
            cn = Gtk.Label(label=f"{s['cn0']:4.1f}")
            cn.add_css_class("mono")
            b.append(cn)
            fq = Gtk.Label(label="L5" if 1100e6 < s["freq"] < 1250e6 else "L1")
            fq.add_css_class("dim")
            b.append(fq)
            adr = Gtk.Label(label="ADR" if s.get("adr") else "—")
            adr.add_css_class("dim")
            b.append(adr)
            self.sats_list.append(b)

    # ---------------------------------------------------------- RTK
    def page_rtk(self):
        v = Gtk.Box(orientation=Gtk.Orientation.VERTICAL)
        c = self.card("Solver")
        self.rtk_sw = Gtk.Switch()
        self.rtk_sw.connect("notify::active", self.on_rtk_toggle)
        c.append(self.row("RTK activo", self.rtk_sw,
                          "rtkrcv + stream RTCM del rover"))
        self.solver_lbl = Gtk.Label(label="", xalign=0)
        self.solver_lbl.add_css_class("dim")
        self.solver_lbl.add_css_class("caption")
        c.append(self.solver_lbl)
        v.append(c)

        n = self.card("NTRIP")
        self.ntrip = {}
        for key, label, pw in (("host", "Servidor", False), ("port", "Puerto", False),
                               ("mount", "Mountpoint", False), ("user", "Usuario", False),
                               ("pass", "Contraseña", True)):
            e = Gtk.Entry()
            e.set_placeholder_text(label)
            if pw:
                e.set_visibility(False)
            e.connect("activate", self.on_ntrip_set, key)
            self.ntrip[key] = e
            n.append(self.row(label, e))
        b = Gtk.Button(label="Guardar NTRIP")
        b.connect("clicked", lambda _b: [self.on_ntrip_set(e, k) for k, e in self.ntrip.items()])
        n.append(b)
        v.append(n)

        s = self.card("Estado RTK")
        self.rtk_lbl = Gtk.Label(label="detenido", xalign=0)
        self.rtk_lbl.add_css_class("mono")
        self.rtk_lbl.set_wrap(True)
        s.append(self.rtk_lbl)
        v.append(s)
        return self.page(v)

    def on_rtk_toggle(self, sw, _p):
        if self._updating:
            return
        rpc({"cmd": "rtk_start" if sw.get_active() else "rtk_stop"})

    def on_ntrip_set(self, entry, key=None):
        if key is None:
            return
        val = entry.get_text().strip()
        cfg = {k: e.get_text().strip() for k, e in self.ntrip.items()}
        if key == "port":
            try:
                cfg["port"] = int(cfg["port"] or 2101)
            except ValueError:
                cfg["port"] = 2101
        rpc({"cmd": "config_set", "config": {"rtk": {"ntrip": cfg}}})
        return False

    # ---------------------------------------------------------- config
    def page_conf(self):
        v = Gtk.Box(orientation=Gtk.Orientation.VERTICAL)
        c = self.card("Servicios de red")
        self.sw_nmea = Gtk.Switch()
        self.sw_gpsd = Gtk.Switch()
        self.port_nmea = Gtk.Entry()
        self.port_gpsd = Gtk.Entry()
        self.port_nmea.set_width_chars(6)
        self.port_gpsd.set_width_chars(6)
        for w, k in ((self.sw_nmea, "nmea_enabled"), (self.sw_gpsd, "gpsd_enabled")):
            w.connect("notify::active", lambda s, _p, kk=k: rpc(
                {"cmd": "config_set", "config": {"net": {kk: s.get_active()}}}))
        c.append(self.row("Servidor NMEA", self.sw_nmea, "TCP con $GPGGA/$GPRMC"))
        c.append(self.row("Puerto NMEA", self.port_nmea))
        c.append(self.row("Servidor gpsd", self.sw_gpsd, "protocolo JSON en TCP"))
        c.append(self.row("Puerto gpsd", self.port_gpsd))
        b = Gtk.Button(label="Aplicar puertos")
        b.connect("clicked", self.on_ports)
        c.append(b)
        v.append(c)

        g = self.card("Motor GNSS")
        self.sw_full = Gtk.Switch()
        self.sw_full.connect("notify::active", lambda s, _p: rpc(
            {"cmd": "config_set", "config": {"gps": {"full_tracking": s.get_active()}}}))
        g.append(self.row("Full tracking", self.sw_full,
                          "Sin duty cycling (mejor fase de portadora)"))
        v.append(g)

        a = self.card("Acerca de")
        l = Gtk.Label(xalign=0, wrap=True)
        l.set_text("gnssrtk 1.0 · medidas HIDL 2.1 del MT6635 · RTKLIB 2.4.3\n"
                   "Daemon: /usr/local/bin/gnssd.py · socket /run/gnssrtk.sock")
        l.add_css_class("dim")
        a.append(l)
        v.append(a)
        return self.page(v)

    def on_ports(self, _b):
        try:
            n = int(self.port_nmea.get_text() or 10110)
            g = int(self.port_gpsd.get_text() or 2947)
        except ValueError:
            return
        rpc({"cmd": "config_set", "config": {"net": {"nmea_port": n, "gpsd_port": g}}})

    # ---------------------------------------------------------- refresh
    def refresh(self):
        if not self.poller.online:
            self.gps_dot.remove_css_class("dot-on")
            self.gps_dot.add_css_class("dot-off")
            self.gps_lbl.set_text("daemon?")
            self.fix_lbl.set_text("sin conexión")
            return True

        snap = self.poller.snap
        cfg = self.poller.config
        gps = snap.get("gps", {})
        fix = snap.get("fix")
        sats = snap.get("sats", [])
        log = snap.get("log", {})
        net = snap.get("net", {})
        rtk = snap.get("rtk", {})

        # estado común
        if gps.get("running") and gps.get("ready"):
            cls, txt = "dot-on", "GPS"
        elif gps.get("running"):
            cls, txt = "dot-warn", "GPS…"
        else:
            cls, txt = "dot-off", "GPS"
        for c in ("dot-on", "dot-off", "dot-warn"):
            self.gps_dot.remove_css_class(c)
        self.gps_dot.add_css_class(cls)
        self.gps_lbl.set_text(txt)

        if fix:
            mode = fix.get("mode", 1)
            self.fix_lbl.set_text({1: "sin fix", 2: "2D", 3: "3D"}.get(mode, "3D"))
        else:
            self.fix_lbl.set_text("sin fix")
        self.sat_lbl.set_text(f"{len(sats)} sats")

        # principal
        self._updating = True
        if self.gps_switch.get_active() != bool(gps.get("running")):
            self.gps_switch.set_active(bool(gps.get("running")))
        self.state_lbl.set_text(
            f"épocas: {gps.get('epoch', 0)}" + (f" · {gps.get('error')}" if gps.get("error") else ""))

        if fix:
            self.pos_lbl.set_text(f"{fix['lat']:.7f}\n{fix['lon']:.7f}")
            self.pos_sub.set_text(f"±{fix['acc']:.1f} m · {fix['ts']}")
            self.f_alt.set_text(f"{fix['alt']:.1f} m")
            self.f_acc.set_text(f"{fix['acc']:.2f} m")
            self.f_spd.set_text(f"{fix['speed']:.2f} m/s")
            self.f_time.set_text(fix["ts"][11:19] if len(fix["ts"]) > 19 else fix["ts"])
        else:
            self.pos_lbl.set_text("—")
            self.pos_sub.set_text("esperando fix")

        self.svc_lbl.set_text(
            f"NMEA  :{cfg['net']['nmea_port']} ({net.get('nmea_clients', 0)} clientes)\n"
            f"gpsd  :{cfg['net']['gpsd_port']} ({net.get('gpsd_clients', 0)} clientes)\n"
            f"RTCM  :{cfg['rtk']['port']} · RTK {'on' if rtk.get('running') else 'off'}")

        # log
        for w, v in ((self.sw_raw, cfg["log"]["raw"]),
                     (self.sw_rinex, cfg["log"]["rinex"]),
                     (self.sw_csv, cfg["log"]["csv"]),
                     (self.sw_nmea, cfg["log"]["nmea"])):
            if w.get_active() != bool(v):
                w.set_active(bool(v))
        if not self.dir_entry.has_focus():
            self.dir_entry.set_text(cfg["log"]["dir"])
        active = bool(log.get("active"))
        self.log_btn.set_label("Parar log" if active else "Iniciar log")
        if active:
            self.log_lbl.set_text("\n".join(f"{k}: {v}" for k, v in log.get("files", {}).items()))
        else:
            self.log_lbl.set_text("sin grabar")

        # satélites
        if sats:
            self.rebuild_sats(sats)

        # sesiones de log (cada 5 s)
        self._tick = getattr(self, "_tick", 0) + 1
        if self._tick % 5 == 0:
            r = rpc({"cmd": "log_list"})
            if r.get("ok"):
                self.rebuild_logs(r.get("logs", []))

        # rtk
        if self.rtk_sw.get_active() != bool(rtk.get("running")):
            self.rtk_sw.set_active(bool(rtk.get("running")))
        sol = rtk.get("solution") or {}
        self.rtk_lbl.set_text(
            f"{rtk.get('status', '—')}\n" +
            (f"{sol.get('line', '')}" if sol else "sin solución"))
        self.solver_lbl.set_text(f"solver: {cfg['rtk']['solver']}")

        # config
        for w, v in ((self.sw_nmea, cfg["net"]["nmea_enabled"]),
                     (self.sw_gpsd, cfg["net"]["gpsd_enabled"]),
                     (self.sw_full, cfg["gps"]["full_tracking"])):
            if w.get_active() != bool(v):
                w.set_active(bool(v))
        if not self.port_nmea.has_focus():
            self.port_nmea.set_text(str(cfg["net"]["nmea_port"]))
        if not self.port_gpsd.has_focus():
            self.port_gpsd.set_text(str(cfg["net"]["gpsd_port"]))
        self._updating = False
        for k, e in self.ntrip.items():
            if not e.has_focus() and not e.get_text():
                e.set_text(str(cfg["rtk"]["ntrip"].get(k, "")))

        return True


class App(Adw.Application):
    def __init__(self):
        super().__init__(application_id="es.umu.gnssrtk")

    def do_activate(self):
        w = self.props.active_window or Window(self)
        w.present()


if __name__ == "__main__":
    App().run(sys.argv)
