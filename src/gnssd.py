#!/usr/bin/env python3
"""gnssd - daemon de posicionamiento GNSS/RTK para FuriPhone.

Dueño del HAL (medidas crudas), de los servicios de red (NMEA, gpsd), del
logging (raw/RINEX/CSV/NMEA) y del solver RTK (rtkrcv).

Socket de control: /run/gnssrtk.sock (NDJSON).
Ejecutar como root:  sudo python3 gnssd.py
"""
import json
import math
import os
import socket
import socketserver
import subprocess
import sys
import threading
import time
from datetime import datetime, timezone

HERE = os.path.dirname(os.path.abspath(__file__))
MEAS_BIN = os.path.join(HERE, "gnssmeas")
CONFIG = "/etc/gnssrtk/config.json"
SOCK = "/run/gnssrtk.sock"
RTK_CONF = "/run/gnssrtk-rtkrcv.conf"
RTK_LOG = "/run/gnssrtk-rtkrcv.log"

DEFAULTS = {
    "gps": {"full_tracking": True},
    "log": {
        "dir": "/home/furios/gnss-logs",
        "raw": True, "rinex": True, "csv": True, "nmea": True,
        "station": "FURI", "interval": 1,
    },
    "net": {
        "nmea_enabled": True, "nmea_port": 10110,
        "gpsd_enabled": True, "gpsd_port": 2947,
    },
    "rtk": {
        "enabled": False,
        "solver": "/usr/bin/rtkrcv",
        "mode": "kinematic",
        "port": 9001,
        "ntrip": {"host": "", "port": 2101, "mount": "", "user": "", "pass": ""},
        "base_obs": "",
        "nav_file": "",
    },
}


def deep_merge(base, over):
    out = dict(base)
    for k, v in (over or {}).items():
        if isinstance(v, dict) and isinstance(out.get(k), dict):
            out[k] = deep_merge(out[k], v)
        else:
            out[k] = v
    return out


def load_config():
    try:
        with open(CONFIG) as f:
            return deep_merge(DEFAULTS, json.load(f))
    except Exception:
        return json.loads(json.dumps(DEFAULTS))


def save_config(cfg):
    os.makedirs(os.path.dirname(CONFIG), exist_ok=True)
    tmp = CONFIG + ".tmp"
    with open(tmp, "w") as f:
        json.dump(cfg, f, indent=2)
    os.replace(tmp, CONFIG)


# ---------------------------------------------------------------- estado
class State:
    def __init__(self):
        self.lock = threading.Lock()
        self.cfg = load_config()
        self.gps_running = False
        self.gps_ready = False
        self.gps_error = ""
        self.epoch = 0
        self.last_meas = None
        self.sats = {}
        self.fix = None
        self.logging = False
        self.log_files = {}
        self.log_started = None
        self.nmea_clients = 0
        self.gpsd_clients = 0
        self.rtk_running = False
        self.rtk_status = ""
        self.rtk_solution = None
        self.started = time.time()

    def snapshot(self):
        with self.lock:
            fix = self.fix
            return {
                "gps": {
                    "running": self.gps_running, "ready": self.gps_ready,
                    "error": self.gps_error, "epoch": self.epoch,
                },
                "fix": fix,
                "sats": sorted(self.sats.values(), key=lambda s: (-s["cn0"], s["id"])),
                "log": {
                    "active": self.logging, "files": self.log_files,
                    "started": self.log_started, "dir": self.cfg["log"]["dir"],
                },
                "net": {
                    "nmea_clients": self.nmea_clients,
                    "gpsd_clients": self.gpsd_clients,
                },
                "rtk": {
                    "running": self.rtk_running, "status": self.rtk_status,
                    "solution": self.rtk_solution,
                },
                "uptime": int(time.time() - self.started),
            }


ST = State()


# ---------------------------------------------------------------- medidas
def meas_reader():
    while True:
        if not ST.gps_running:
            time.sleep(0.3)
            continue
        try:
            p = subprocess.Popen(
                [MEAS_BIN], stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                text=True, bufsize=1,
            )
        except Exception as e:
            with ST.lock:
                ST.gps_error = f"no puedo lanzar gnssmeas: {e}"
                ST.gps_running = False
            time.sleep(1)
            continue
        with ST.lock:
            ST.gps_ready = False
            ST.gps_error = ""
        try:
            for line in p.stdout:
                if not ST.gps_running:
                    break
                line = line.strip()
                if not line:
                    continue
                try:
                    d = json.loads(line)
                except Exception:
                    continue
                if d.get("type") == "ready":
                    with ST.lock:
                        ST.gps_ready = True
                    continue
                if d.get("type") != "meas":
                    continue
                epoch = d["epoch"]
                sats = {}
                clk = d.get("clock", {})
                t_rx = (clk.get("time_ns", 0) - clk.get("full_bias", 0))
                week_ns = 7 * 86400 * 1000000000
                week = int(t_rx // week_ns) if t_rx > 0 else 0
                for s in d.get("sv", []):
                    pr = 0.0
                    if t_rx and s.get("rx"):
                        t_tx = week * week_ns + s["rx"]
                        pr = (t_rx - t_tx) * 1e-9 * 299792458.0
                        if pr < 1e6 or pr > 1e8:
                            pr = 0.0
                    s["pr"] = pr
                    key = (s["sys"], s["id"])
                    sats[key] = {
                        "sys": s["sys"], "id": s["id"],
                        "cn0": s["cn0"], "state": s["state"],
                        "adr": s["adr_state"], "freq": s["freq"],
                        "cp": s["cp"], "prr": s["prr"],
                        "lock": "3D" if s["state"] & 0x8 else
                                ("2D" if s["state"] & 0x2 else
                                 ("1D" if s["state"] & 0x1 else "-")),
                    }
                with ST.lock:
                    ST.epoch = epoch
                    ST.last_meas = d
                    ST.sats = sats
                LOGGER.on_meas(d)
                RTCM_BRIDGE.on_meas(d)
        finally:
            try:
                p.terminate()
                p.wait(timeout=2)
            except Exception:
                try:
                    p.kill()
                except Exception:
                    pass
            with ST.lock:
                ST.gps_ready = False
        time.sleep(0.5)


# ---------------------------------------------------------------- fix (GeoClue)
def fix_poller():
    import gi
    gi.require_version("Gio", "2.0")
    from gi.repository import Gio, GLib

    bus = Gio.bus_get_sync(Gio.BusType.SYSTEM, None)
    mgr = Gio.DBusProxy.new_sync(bus, Gio.DBusProxyFlags.NONE, None,
                                 "org.freedesktop.GeoClue2",
                                 "/org/freedesktop/GeoClue2/Manager",
                                 "org.freedesktop.GeoClue2.Manager", None)
    res = mgr.call_sync("CreateClient", None, Gio.DBusCallFlags.NONE, -1, None)
    path = res.unpack()[0]
    client = Gio.DBusProxy.new_sync(bus, Gio.DBusProxyFlags.NONE, None,
                                    "org.freedesktop.GeoClue2", path,
                                    "org.freedesktop.GeoClue2.Client", None)

    def setprop(name, value):
        client.call_sync("org.freedesktop.DBus.Properties.Set",
                         GLib.Variant("(ssv)", ("org.freedesktop.GeoClue2.Client",
                                                name, value)),
                         Gio.DBusCallFlags.NONE, -1, None)

    setprop("DesktopId", GLib.Variant("s", "gnssrtk"))
    setprop("RequestedAccuracyLevel", GLib.Variant("u", 8))

    def on_signal(_p, _s, _sig, params):
        _old, new = params.unpack()
        loc = Gio.DBusProxy.new_sync(bus, Gio.DBusProxyFlags.NONE, None,
                                     "org.freedesktop.GeoClue2", new,
                                     "org.freedesktop.GeoClue2.Location", None)
        g = lambda n: loc.get_cached_property(n).unpack()
        ts = g("Timestamp")
        fix = {
            "lat": g("Latitude"), "lon": g("Longitude"),
            "alt": g("Altitude"), "acc": g("Accuracy"),
            "speed": g("Speed"), "track": g("Heading"),
            "ts": ts.isoformat() if hasattr(ts, "isoformat") else str(ts),
            "mode": 3 if g("Accuracy") and g("Accuracy") < 15 else 2,
        }
        with ST.lock:
            ST.fix = fix

    bus.signal_subscribe("org.freedesktop.GeoClue2", "org.freedesktop.GeoClue2.Client",
                         "LocationUpdated", path, None,
                         Gio.DBusSignalFlags.NONE, on_signal)
    client.call_sync("Start", None, Gio.DBusCallFlags.NONE, -1, None)
    GLib.MainLoop().run()


# ---------------------------------------------------------------- NMEA
def nmea_checksum(body):
    c = 0
    for ch in body:
        c ^= ord(ch)
    return f"${body}*{c:02X}\r\n"


def fmt_lat(v, hemi):
    v = abs(v)
    d = int(v)
    m = (v - d) * 60.0
    return f"{d:02d}{m:07.4f},{hemi}"


def fmt_lon(v, hemi):
    v = abs(v)
    d = int(v)
    m = (v - d) * 60.0
    return f"{d:03d}{m:07.4f},{hemi}"


def build_nmea():
    with ST.lock:
        fix = ST.fix
        sats = list(ST.sats.values())
        used = len(sats)
    body = []
    now = datetime.now(timezone.utc)
    t = now.strftime("%H%M%S") + f".{now.microsecond // 1000:03d}"
    d = now.strftime("%d%m%y")
    if not fix:
        body.append(nmea_checksum(f"GPGGA,{t},,,,,0,00,99.9,,M,,M,,"))
        body.append(nmea_checksum(f"GPRMC,{t},V,,,,,{d},,,N"))
        return "".join(body)
    lat = fmt_lat(fix["lat"], "N" if fix["lat"] >= 0 else "S")
    lon = fmt_lon(fix["lon"], "E" if fix["lon"] >= 0 else "W")
    body.append(nmea_checksum(
        f"GPGGA,{t},{lat},{lon},{fix['mode']},{used:02d},0.9,"
        f"{fix['alt']:.1f},M,0.0,M,,"))
    body.append(nmea_checksum(
        f"GPRMC,{t},A,{lat},{lon},{fix['speed']:.2f},{fix['track']:.1f},{d},,,A"))
    body.append(nmea_checksum(
        f"GPGSA,A,3,{','.join(str(s['id']) for s in sats[:12])},,"
        f"1.5,0.9,1.2"))
    return "".join(body)


class NmeaHandler(socketserver.BaseRequestHandler):
    def handle(self):
        with ST.lock:
            ST.nmea_clients += 1
        try:
            self.request.settimeout(1.0)
            while True:
                self.request.sendall(build_nmea().encode())
                time.sleep(1.0)
        except Exception:
            pass
        finally:
            with ST.lock:
                ST.nmea_clients -= 1


# ---------------------------------------------------------------- gpsd
GPSD_VERSION = ('{"class":"VERSION","release":"gnssrtk-1.0",'
                '"rev":"1.0","proto_major":3,"proto_minor":15}\r\n')


def gpsd_tpv():
    with ST.lock:
        fix = ST.fix
        n = len(ST.sats)
    if not fix:
        return '{"class":"TPV","device":"/dev/gnss","mode":1,"status":0}\r\n'
    return ('{"class":"TPV","device":"/dev/gnss","mode":%d,"time":"%s",'
            '"lat":%.8f,"lon":%.8f,"alt":%.3f,"epx":%.2f,"epy":%.2f,'
            '"speed":%.3f,"track":%.2f,"status":%d,"satellites":%d}\r\n' % (
                fix["mode"], fix["ts"], fix["lat"], fix["lon"], fix["alt"],
                fix["acc"], fix["acc"], fix["speed"], fix["track"],
                1 if fix["mode"] >= 3 else 0, n))


def gpsd_sky():
    with ST.lock:
        sats = list(ST.sats.values())
    arr = []
    for s in sats:
        arr.append('{"PRN":%d,"gnssid":%d,"svid":%d,"el":null,"az":null,'
                   '"ss":%.1f,"used":%s,"lock":%s}' % (
                       s["id"], s["sys"], s["id"], s["cn0"],
                       "true" if s["lock"] == "3D" else "false",
                       json.dumps(s["lock"])))
    return ('{"class":"SKY","device":"/dev/gnss","satellites":[%s]}\r\n'
            % ",".join(arr))


class GpsdHandler(socketserver.BaseRequestHandler):
    def handle(self):
        with ST.lock:
            ST.gpsd_clients += 1
        watch = False
        try:
            self.request.sendall(GPSD_VERSION.encode())
            self.request.settimeout(0.2)
            last = 0
            while True:
                try:
                    data = self.request.recv(1024).decode(errors="ignore")
                except socket.timeout:
                    data = ""
                if data:
                    for line in data.splitlines():
                        if line.startswith("?WATCH"):
                            watch = 'true' in line
                            self.request.sendall(
                                ('{"class":"WATCH","enable":%s}\r\n'
                                 % ("true" if watch else "false")).encode())
                        elif line.startswith("?TPV"):
                            self.request.sendall(gpsd_tpv().encode())
                        elif line.startswith("?SKY"):
                            self.request.sendall(gpsd_sky().encode())
                        elif line.startswith("?DEVICES"):
                            self.request.sendall(
                                b'{"class":"DEVICES","devices":['
                                b'{"class":"DEVICE","path":"/dev/gnss",'
                                b'"driver":"mtk-hidl"}]}\r\n')
                        elif line.startswith("?DEVICE"):
                            self.request.sendall(
                                b'{"class":"DEVICE","path":"/dev/gnss",'
                                b'"driver":"mtk-hidl","native":0}\r\n')
                if watch and time.time() - last >= 1.0:
                    last = time.time()
                    self.request.sendall(gpsd_tpv().encode())
                    self.request.sendall(gpsd_sky().encode())
                time.sleep(0.05)
        except Exception:
            pass
        finally:
            with ST.lock:
                ST.gpsd_clients -= 1


class ThreadedTCP(socketserver.ThreadingTCPServer):
    allow_reuse_address = True
    daemon_threads = True


# ---------------------------------------------------------------- logging
class Logger:
    def __init__(self):
        self.active = False
        self.fh = {}
        self.paths = {}
        self.rinex_hdr = False

    def start(self):
        cfg = ST.cfg["log"]
        d = os.path.join(cfg["dir"], datetime.now().strftime("%Y%m%d-%H%M%S"))
        os.makedirs(d, exist_ok=True)
        self.paths = {"dir": d}
        if cfg["raw"]:
            self.paths["raw"] = os.path.join(d, "raw.ndjson")
            self.fh["raw"] = open(self.paths["raw"], "a")
        if cfg["csv"]:
            self.paths["csv"] = os.path.join(d, "track.csv")
            self.fh["csv"] = open(self.paths["csv"], "a")
            if self.fh["csv"].tell() == 0:
                self.fh["csv"].write("utc,lat,lon,alt,acc,speed,track,mode,sats\n")
        if cfg["nmea"]:
            self.paths["nmea"] = os.path.join(d, "track.nmea")
            self.fh["nmea"] = open(self.paths["nmea"], "a")
        if cfg["rinex"]:
            self.paths["rinex"] = os.path.join(d, "rover.obs")
            self.fh["rinex"] = open(self.paths["rinex"], "a")
            self.rinex_hdr = False
        self.active = True
        with ST.lock:
            ST.logging = True
            ST.log_files = dict(self.paths)
            ST.log_started = datetime.now(timezone.utc).isoformat()

    def stop(self):
        self.active = False
        for f in self.fh.values():
            try:
                f.close()
            except Exception:
                pass
        self.fh = {}
        with ST.lock:
            ST.logging = False

    def _rinex_header(self, t):
        cfg = ST.cfg["log"]
        h = []
        h.append(f"{'3.04':>9}{'OBSERVATION DATA':>20}{'M':>1}{'RINEX VERSION / TYPE':>21}")
        h.append(f"{'gnssrtk':>20}{'FURIOS':>20}{datetime.utcnow():%Y%m%d %H%M%S}{'UTC':>3} {'PGM / RUN BY / DATE'}")
        h.append(f"{cfg['station']:<60}{'MARKER NAME'}")
        h.append(f"{'FURIOS':<20}{'FuriPhone':<20}{'':<20}{'MARKER TYPE':<20}")
        h.append(f"{'OBSERVER':<20}{'AGENCY':<40}{'OBSERVER / AGENCY'}")
        h.append(f"{'0000000000':<20}{'FURIPHONE':<20}{'1.0':<20}{'REC # / TYPE / VERS'}")
        h.append(f"{'':<20}{'MT6635':<20}{'':<20}{'ANT # / TYPE'}")
        h.append(f"{0.0:14.4f}{0.0:14.4f}{0.0:14.4f}{'ANTENNA: DELTA H/E/N':>26}")
        h.append(f"{'G':>1}{8:>6}{'':>54}{'SYS / # / OBS TYPES':>20}")
        h.append(f"{'':>6}{'C1C L1C D1C S1C C5Q L5Q D5Q S5Q':>54}{'':>20}")
        h.append(f"{'E':>1}{6:>6}{'':>54}{'SYS / # / OBS TYPES':>20}")
        h.append(f"{'':>6}{'C1C L1C D1C S1C C7Q L7Q':>54}{'':>20}")
        h.append(f"{time.time():20.6f}{0.1:15.7f}{'':>24}{'TIME OF FIRST OBS'}")
        h.append(f"{'':<60}{'END OF HEADER'}")
        return "\n".join(h) + "\n"

    def on_meas(self, d):
        if not self.active:
            return
        try:
            if "raw" in self.fh:
                self.fh["raw"].write(json.dumps(d, separators=(",", ":")) + "\n")
                self.fh["raw"].flush()
            if "rinex" in self.fh:
                self._write_rinex(d)
        except Exception:
            pass

    def _write_rinex(self, d):
        now = datetime.now(timezone.utc)
        if not self.rinex_hdr:
            self.fh["rinex"].write(self._rinex_header(now))
            self.rinex_hdr = True
        lines = [f"> {now:%Y %m %d %H %M %S}.{now.microsecond // 1000:03d}  0 {len(d.get('sv', [])):2d}"]
        blank = " " * 16
        for s in d.get("sv", []):
            sysn = s["sys"]
            freq = s.get("freq") or 0
            if sysn == 0:
                slots = ["1C", "1C", "1C", "1C", "5Q", "5Q", "5Q", "5Q"]
                sysc, nslot = "G", 8
            elif sysn in (2, 3, 6):
                slots = ["1C", "1C", "1C", "1C", "7Q", "7Q"]
                sysc, nslot = "E", 6
            else:
                continue
            pr = s.get("pr", 0.0)
            if not pr:
                continue
            band = "1" if 1500e6 < freq < 1650e6 else "5"
            if sysc == "E":
                band = "1" if 1500e6 < freq < 1650e6 else "7"
            base = 0 if band == "1" else (4 if sysc == "G" else 4)
            cp = s.get("cp", 0.0) or 0.0
            dr = s.get("prr", 0.0) * (-freq / 299792458.0)
            snr = s.get("cn0", 0.0)
            lli = 0 if s.get("adr_state", 0) & 1 else 1
            ss = int(max(1, min(9, round(snr / 6.0))))
            fields = [blank] * nslot
            fields[base + 0] = f"{pr:14.3f}{lli}{ss}"
            fields[base + 1] = f"{cp:14.3f}{lli}{ss}"
            fields[base + 2] = f"{dr:14.3f}{lli}{ss}"
            fields[base + 3] = f"{snr:14.3f}{lli}{ss}"
            lines.append(f"{sysc}{s['id']:02d}" + "".join(fields))
        self.fh["rinex"].write("\n".join(lines) + "\n")
        self.fh["rinex"].flush()

    def on_fix(self):
        if not self.active:
            return
        with ST.lock:
            fix = ST.fix
            n = len(ST.sats)
        if not fix:
            return
        try:
            if "csv" in self.fh:
                self.fh["csv"].write(
                    f"{fix['ts']},{fix['lat']:.8f},{fix['lon']:.8f},"
                    f"{fix['alt']:.2f},{fix['acc']:.2f},{fix['speed']:.3f},"
                    f"{fix['track']:.2f},{fix['mode']},{n}\n")
                self.fh["csv"].flush()
            if "nmea" in self.fh:
                self.fh["nmea"].write(build_nmea())
                self.fh["nmea"].flush()
        except Exception:
            pass


LOGGER = Logger()


def fix_ticker():
    while True:
        time.sleep(1.0)
        LOGGER.on_fix()


# ---------------------------------------------------------------- RTCM / RTK
class RtcmBridge:
    """Servidor TCP con el stream RTCM del rover y gestión de rtkrcv."""

    def __init__(self):
        self.clients = []
        self.srv = None
        self.port = None
        self.proc = None

    def ensure_server(self, port):
        if self.srv and self.port == port:
            return
        self.stop_server()
        self.srv = socket.socket()
        self.srv.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        self.srv.bind(("127.0.0.1", port))
        self.srv.listen(4)
        self.port = port
        threading.Thread(target=self._accept, daemon=True).start()

    def _accept(self):
        while True:
            try:
                c, _ = self.srv.accept()
                self.clients.append(c)
            except Exception:
                return

    def stop_server(self):
        for c in self.clients:
            try:
                c.close()
            except Exception:
                pass
        self.clients = []
        if self.srv:
            try:
                self.srv.close()
            except Exception:
                pass
        self.srv = None

    def on_meas(self, d):
        if not ST.cfg["rtk"]["enabled"] or not self.clients:
            return
        try:
            import rtcm
            clk = d.get("clock", {})
            t_rx = clk.get("time_ns", 0) - clk.get("full_bias", 0)
            week_ms = 7 * 24 * 3600 * 1000
            epoch_ms = int(t_rx // 1000000) % week_ms if t_rx > 0 else 0
            for frame in rtcm.encode_epoch(d.get("sv", []), epoch_ms):
                for c in list(self.clients):
                    try:
                        c.sendall(frame)
                    except Exception:
                        self.clients.remove(c)
        except Exception as e:
            with ST.lock:
                ST.rtk_status = f"rtcm error: {e}"

    def start(self):
        cfg = ST.cfg["rtk"]
        self.ensure_server(cfg["port"])
        n = cfg["ntrip"]
        lines = [
            "pos1-posmode=2",
            "pos1-frequency=2",
            "pos1-soltype=0",
            "pos1-elmask=10",
            "pos1-ionoopt=1",
            "pos1-tropopt=1",
            "inpstr1-type=4",
            "inpstr1-path=127.0.0.1:%d" % cfg["port"],
            "outstr1-type=5",
            "outstr1-path=:9010",
        ]
        if n.get("host") and n.get("mount"):
            pwd = f"{n['user']}:{n['pass']}@" if n.get("user") else ""
            lines += [
                "inpstr2-type=3",
                "inpstr2-path=%s%s:%s/%s" % (pwd, n["host"], n["port"], n["mount"]),
                "inpstr2-nmeareq=0",
            ]
        with open(RTK_CONF, "w") as f:
            f.write("\n".join(lines) + "\n")
        try:
            self.proc = subprocess.Popen([cfg["solver"], "-s", "-o", RTK_CONF, "-p", "9020"],
                                         stdout=subprocess.DEVNULL,
                                         stderr=subprocess.DEVNULL)
        except Exception as e:
            with ST.lock:
                ST.rtk_status = f"solver error: {e}"
                ST.rtk_running = False
            return
        with ST.lock:
            ST.rtk_running = True
            ST.rtk_status = "running"
        threading.Thread(target=self._watch, daemon=True).start()
        threading.Thread(target=self._nmea_reader, daemon=True).start()

    def _nmea_reader(self):
        while self.proc and self.proc.poll() is None:
            try:
                c = socket.create_connection(("127.0.0.1", 9010), timeout=2)
                c.settimeout(2)
                buf = b""
                while self.proc and self.proc.poll() is None:
                    chunk = c.recv(1024)
                    if not chunk:
                        break
                    buf += chunk
                    while b"\n" in buf:
                        line, buf = buf.split(b"\n", 1)
                        self._parse_nmea(line.decode(errors="ignore").strip())
            except Exception:
                time.sleep(2)

    def _parse_nmea(self, line):
        if line.startswith("$GNGGA") or line.startswith("$GPGGA"):
            p = line.split(",")
            if len(p) > 8 and p[2]:
                with ST.lock:
                    ST.rtk_solution = {"q": p[6], "sats": p[7], "line": line}

    def _watch(self):
        p = self.proc
        while p and p.poll() is None:
            self._read_solution()
            time.sleep(1.0)
        with ST.lock:
            ST.rtk_running = False
            ST.rtk_status = f"solver exited ({p.returncode if p else '?'})"

    def _read_solution(self):
        try:
            with open(RTK_LOG.replace(".log", ".nmea")) as f:
                lines = f.readlines()[-5:]
            for line in reversed(lines):
                if line.startswith("$GNGGA") or line.startswith("$GPGGA"):
                    parts = line.split(",")
                    if len(parts) > 8 and parts[2]:
                        with ST.lock:
                            ST.rtk_solution = {
                                "lat": parts[2], "lon": parts[4],
                                "q": parts[6], "sats": parts[7],
                                "line": line.strip(),
                            }
                    break
        except Exception:
            pass

    def stop(self):
        if self.proc:
            try:
                self.proc.terminate()
                self.proc.wait(timeout=3)
            except Exception:
                try:
                    self.proc.kill()
                except Exception:
                    pass
        self.proc = None
        with ST.lock:
            ST.rtk_running = False
            ST.rtk_status = "stopped"


RTCM_BRIDGE = RtcmBridge()


# ---------------------------------------------------------------- control
def handle_cmd(req):
    cmd = req.get("cmd")
    if cmd == "status":
        return {"ok": True, "state": ST.snapshot(), "config": ST.cfg}
    if cmd == "config_get":
        return {"ok": True, "config": ST.cfg}
    if cmd == "config_set":
        cfg = deep_merge(ST.cfg, req.get("config", {}))
        ST.cfg = cfg
        save_config(cfg)
        return {"ok": True, "config": cfg}
    if cmd == "gps_start":
        ST.gps_running = True
        ST.gps_error = ""
        return {"ok": True}
    if cmd == "gps_stop":
        ST.gps_running = False
        return {"ok": True}
    if cmd == "log_start":
        if not LOGGER.active:
            LOGGER.start()
        return {"ok": True, "files": LOGGER.paths}
    if cmd == "log_stop":
        LOGGER.stop()
        return {"ok": True}
    if cmd == "rtk_start":
        ST.cfg["rtk"]["enabled"] = True
        save_config(ST.cfg)
        RTCM_BRIDGE.start()
        return {"ok": True}
    if cmd == "rtk_stop":
        ST.cfg["rtk"]["enabled"] = False
        save_config(ST.cfg)
        RTCM_BRIDGE.stop()
        return {"ok": True}
    if cmd == "log_list":
        d = ST.cfg["log"]["dir"]
        out = []
        try:
            for name in sorted(os.listdir(d), reverse=True)[:40]:
                p = os.path.join(d, name)
                if os.path.isdir(p):
                    out.append({"name": name, "files": sorted(os.listdir(p))})
        except Exception:
            pass
        return {"ok": True, "logs": out}
    if cmd == "solver_check":
        path = ST.cfg["rtk"]["solver"]
        return {"ok": True, "present": os.path.exists(path)}
    return {"ok": False, "error": f"comando desconocido: {cmd}"}


class CtlHandler(socketserver.StreamRequestHandler):
    def handle(self):
        for line in self.rfile:
            try:
                req = json.loads(line.decode())
                resp = handle_cmd(req)
            except Exception as e:
                resp = {"ok": False, "error": str(e)}
            try:
                self.wfile.write((json.dumps(resp) + "\n").encode())
            except Exception:
                return


class CtlServer(socketserver.ThreadingUnixStreamServer):
    daemon_threads = True


def main():
    if os.geteuid() != 0:
        print("hay que ejecutar como root (acceso a /dev/hwbinder)", file=sys.stderr)
        return 1
    if os.path.exists(SOCK):
        os.unlink(SOCK)
    threading.Thread(target=meas_reader, daemon=True).start()
    threading.Thread(target=fix_poller, daemon=True).start()
    threading.Thread(target=fix_ticker, daemon=True).start()

    if ST.cfg["rtk"].get("enabled"):
        threading.Timer(2.0, RTCM_BRIDGE.start).start()

    if ST.cfg["net"]["nmea_enabled"]:
        nmea_srv = ThreadedTCP(("0.0.0.0", ST.cfg["net"]["nmea_port"]), NmeaHandler)
        threading.Thread(target=nmea_srv.serve_forever, daemon=True).start()
    if ST.cfg["net"]["gpsd_enabled"]:
        threading.Thread(target=ThreadedTCP(("0.0.0.0", ST.cfg["net"]["gpsd_port"]),
                                            GpsdHandler).serve_forever,
                         daemon=True).start()

    srv = CtlServer(SOCK, CtlHandler)
    os.chmod(SOCK, 0o666)
    print(f"gnssd listo ({SOCK})", flush=True)
    try:
        srv.serve_forever()
    finally:
        LOGGER.stop()
        RTCM_BRIDGE.stop()


if __name__ == "__main__":
    sys.exit(main())
