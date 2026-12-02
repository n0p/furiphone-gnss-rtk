"""Codificador RTCM 3.3 mínimo: MSM4 para GPS (1074) y Galileo (1094).

Suficiente para alimentar a RTKLIB (rtkrcv) con las observables del rover.
"""
import math

C_LIGHT = 299792458.0

# máscaras de señal MSM4
GPS_SIGNALS = ["1C", "2W", "5Q"]      # L1 C/A, L2, L5
GAL_SIGNALS = ["1C", "7Q", "8Q"]      # E1, E5b, E5a

GPS_MSG = 1074
GAL_MSG = 1094


def crc24q(data: bytes) -> int:
    crc = 0
    for b in data:
        crc ^= b << 16
        for _ in range(8):
            crc <<= 1
            if crc & 0x1000000:
                crc ^= 0x1864CFB
    return crc & 0xFFFFFF


class BitWriter:
    def __init__(self):
        self.bits = []

    def u(self, value, n):
        v = int(value) & ((1 << n) - 1)
        for i in range(n - 1, -1, -1):
            self.bits.append((v >> i) & 1)

    def i(self, value, n):
        v = int(value)
        if v < 0:
            v += 1 << n
        self.u(v, n)

    def bytes(self):
        bits = self.bits + [0] * ((8 - len(self.bits) % 8) % 8)
        out = bytearray()
        for i in range(0, len(bits), 8):
            b = 0
            for bit in bits[i:i + 8]:
                b = (b << 1) | bit
            out.append(b)
        return bytes(out)


def frame(payload: bytes) -> bytes:
    head = bytes([0xD3, (len(payload) >> 8) & 0x03, len(payload) & 0xFF])
    crc = crc24q(head + payload)
    return head + payload + crc.to_bytes(3, "big")


def _signal_index(freq, signals, band_of):
    band = band_of(freq)
    try:
        return signals.index(band)
    except ValueError:
        return None


def _band_gps(freq):
    if abs(freq - 1575420000) < 3e6:
        return "1C"
    if abs(freq - 1227600000) < 3e6:
        return "2W"
    if abs(freq - 1176450000) < 3e6:
        return "5Q"
    return None


def _band_gal(freq):
    if abs(freq - 1575420000) < 3e6:
        return "1C"
    if abs(freq - 1207140000) < 3e6:
        return "7Q"
    if abs(freq - 1176450000) < 3e6:
        return "8Q"
    return None


def msm4(msg_num, epoch_ms, sats, signals, band_of, ref_id=0):
    """sats: lista de dicts {id, freq, pr, cp, lock, half, cnr} (pr en m, cp en ciclos)."""
    # agrupar por satélite
    per_sat = {}
    for s in sats:
        band = band_of(s["freq"])
        if band is None or band not in signals:
            continue
        per_sat.setdefault(int(s["id"]), {})[signals.index(band)] = s

    ids = sorted(per_sat)[:64]
    nsat = len(ids)
    nsig = len(signals)
    sat_mask = 0
    for idx, sv in enumerate(ids):
        sat_mask |= 1 << (63 - idx)
    sig_mask = 0
    for j in range(nsig):
        sig_mask |= 1 << (31 - j)
    cells = []
    cell_mask = 0
    for i, sv in enumerate(ids):
        for j in range(nsig):
            if j in per_sat[sv]:
                cells.append((i, j, per_sat[sv][j]))
                cell_mask |= 1 << (nsat * nsig - 1 - (i * nsig + j))

    w = BitWriter()
    w.u(msg_num, 12)
    w.u(ref_id, 12)
    w.u(epoch_ms, 30)
    w.u(0, 1)      # multiple message
    w.u(0, 3)      # IODS
    w.u(0, 7)
    w.u(0, 2)
    w.u(0, 3)
    w.u(0, 1)
    w.u(sat_mask, 64)
    w.u(sig_mask, 32)
    w.u(cell_mask, nsat * nsig)

    # datos de satélite (MSM4: sólo rango aproximado)
    rough = []
    for sv in ids:
        # usar la primera señal disponible para el rango
        any_sig = next(iter(per_sat[sv].values()))
        pr = any_sig["pr"]
        r = int(pr / C_LIGHT * 1000.0) & 0xFF
        rough.append(r)
        w.u(r, 8)

    # datos de señal
    stride = nsat * nsig
    for (i, j, s) in cells:
        pr = s["pr"]
        cp = s.get("cp") or 0.0
        # MSM4: PR fina 15 bits (1 ms), fase 22 bits (1/1024 ciclo), lock 4 bits
        fine_pr = pr - rough[i] * C_LIGHT / 1000.0
        w.u(int(round(fine_pr / (C_LIGHT / 1000.0) * (1 << 15))), 15)
        frac = cp - math.floor(cp / 1024.0) * 1024.0
        w.u(int(round(frac * 1024.0)), 22)
        w.u(int(s.get("lock", 0)) & 0xF, 4)
        w.u(1 if s.get("half") else 0, 1)
        w.u(int(max(0, min(63, round(s.get("cnr", 0) / 2.0)))), 6)
    return frame(w.bytes())


def encode_epoch(meas, epoch_ms, ref_id=1):
    """meas: lista de medidas del HAL. Devuelve lista de tramas RTCM."""
    out = []
    gps = []
    gal = []
    for m in meas:
        freq = m.get("freq") or 0
        sysn = m.get("sys")
        if sysn == 0 or (abs(freq - 1575420000) < 3e6 and sysn == 0):
            band = _band_gps(freq)
            if band:
                gps.append({
                    "id": m["id"], "freq": freq,
                    "pr": m.get("pr_m") or (m.get("rx", 0) / 1e9 * C_LIGHT),
                    "cp": m.get("cp") or 0.0,
                    "lock": m.get("lock", 0),
                    "half": bool(m.get("half")),
                    "cnr": m.get("cn0", 0),
                })
        elif sysn in (2, 3, 6) or freq > 1.1e9:
            band = _band_gal(freq)
            if band:
                gal.append({
                    "id": m["id"], "freq": freq,
                    "pr": m.get("pr_m") or (m.get("rx", 0) / 1e9 * C_LIGHT),
                    "cp": m.get("cp") or 0.0,
                    "lock": m.get("lock", 0),
                    "half": bool(m.get("half")),
                    "cnr": m.get("cn0", 0),
                })
    if gps:
        out.append(msm4(GPS_MSG, epoch_ms, gps, GPS_SIGNALS, _band_gps, ref_id))
    if gal:
        out.append(msm4(GAL_MSG, epoch_ms, gal, GAL_SIGNALS, _band_gal, ref_id))
    return out


if __name__ == "__main__":
    # prueba rápida de estructura
    m = [{"id": 12, "sys": 0, "freq": 1575420032, "pr_m": 21000000.0,
          "cp": 110000000.5, "lock": 3, "cnr": 40}]
    for f in encode_epoch(m, 123456789):
        print(f.hex())
