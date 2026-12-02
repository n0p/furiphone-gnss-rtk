#!/usr/bin/env python3
"""Mapea qué interfaz devuelve cada getExtension* de IGnss 2.0."""
import re
import subprocess
import time

import gbinder

sm = gbinder.ServiceManager("/dev/hwbinder")
o, _ = sm.get_service_sync("android.hardware.gnss@2.0::IGnss/default")
c = gbinder.Client(o, [("android.hardware.gnss@2.0::IGnss", 34)])


def last_warn():
    out = subprocess.run(["/usr/sbin/logcat", "-d", "-t", "25"],
                         capture_output=True, text=True).stdout
    m = re.findall(r"expected '([^']+)' but read '([^']+)'", out)
    return m[-1] if m else None


for getter in range(25, 34):
    req = c.new_request(getter)
    rep, st = c.transact_sync_reply(getter, req)
    if rep is None:
        print(f"{getter}: sin respuesta (st={st})", flush=True)
        continue
    r = rep.init_reader()
    if r is None:
        print(f"{getter}: reply sin reader", flush=True)
        continue
    r.read_int32()
    try:
        obj = r.read_object()
    except Exception as e:
        print(f"{getter}: sin objeto ({e})", flush=True)
        continue
    if obj is None or obj.is_dead():
        print(f"{getter}: objeto muerto", flush=True)
        continue
    cl = gbinder.Client(obj, [("android.hardware.gnss@2.0::IGnssMeasurement", 5)])
    before = last_warn()
    try:
        rq = cl.new_request(1)
        cl.transact_sync_reply(1, rq)
    except Exception:
        pass
    time.sleep(0.05)
    after = last_warn()
    iface = after[0] if after and after != before else "?"
    print(f"{getter}: {iface}", flush=True)
