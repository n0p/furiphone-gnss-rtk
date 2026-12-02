#!/usr/bin/env python3
"""Mapea códigos de transacción HIDL de IGnss a su interfaz, usando los
avisos 'enforceInterface expected X but read Y' del HAL como oráculo."""
import re
import subprocess
import time

import gbinder

SM = gbinder.ServiceManager("/dev/hwbinder")
SVC = "android.hardware.gnss@2.0::IGnss/default"
IFACE = "android.hardware.gnss@2.0::IGnss"

o, st = SM.get_service_sync(SVC)
cl = gbinder.Client(o, [(IFACE, 40)])


def last_warn():
    out = subprocess.run(["/usr/sbin/logcat", "-d", "-t", "40"],
                         capture_output=True, text=True).stdout
    m = re.findall(r"expected '([^']+)' but read '([^']+)'", out)
    return m[-1] if m else None


for code in range(1, 41):
    before = last_warn()
    try:
        req = cl.new_request(code)
        rep, st = cl.transact_sync_reply(code, req)
    except Exception as e:
        print(f"{code:2d} exc {e}")
        continue
    time.sleep(0.05)
    after = last_warn()
    info = f"{code:2d} st={st}"
    if after and after != before:
        info += f"  esperado={after[0]}"
    print(info, flush=True)
