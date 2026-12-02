#!/bin/sh
# Instalador de furiphone-gnss-rtk (FuriPhone FLX1 / FuriOS)
set -eu

PREFIX=${PREFIX:-/usr/local}
LIBDIR=$PREFIX/lib/gnssrtk
SRC=$(CDPATH= cd -- "$(dirname -- "$0")" && pwd)

if [ "$(id -u)" -ne 0 ]; then
    echo "ejecútalo como root (sudo ./install.sh)" >&2
    exit 1
fi

echo "==> comprobando dependencias"
command -v gcc >/dev/null || { echo "falta gcc" >&2; exit 1; }
python3 -c 'import gi' 2>/dev/null || { echo "falta python3-gi" >&2; exit 1; }

echo "==> compilando gnssmeas"
if pkg-config --exists gbinder-1.0 2>/dev/null; then
    CFGLAGS=$(pkg-config --cflags gbinder-1.0)
    LDLAGS=$(pkg-config --libs gbinder-1.0)
else
    CFGLAGS="-I/usr/include/gbinder -I/usr/include/gutil"
    LDLAGS="-lgbinder"
fi
gcc -O2 -o /tmp/gnssmeas "$SRC/src/gnssmeas.c" $CFGLAGS $LDLAGS -lglib-2.0

echo "==> instalando en $LIBDIR"
install -d "$LIBDIR"
install -m 755 /tmp/gnssmeas "$LIBDIR/gnssmeas"
install -m 644 "$SRC/src/gnssd.py" "$SRC/src/rtcm.py" "$SRC/src/gnssrtk.py" "$LIBDIR/"
install -d /etc/gnssrtk

printf '#!/bin/sh\nexec /usr/bin/python3 %s/gnssd.py "$@"\n' "$LIBDIR" > "$PREFIX/bin/gnssd"
printf '#!/bin/sh\nexec /usr/bin/python3 %s/gnssrtk.py "$@"\n' "$LIBDIR" > "$PREFIX/bin/gnssrtk"
chmod 755 "$PREFIX/bin/gnssd" "$PREFIX/bin/gnssrtk"

echo "==> systemd y lanzador"
install -m 644 "$SRC/systemd/gnssrtk.service" /etc/systemd/system/gnssrtk.service
install -d "$PREFIX/share/applications"
install -m 644 "$SRC/desktop/gnssrtk.desktop" "$PREFIX/share/applications/gnssrtk.desktop"

echo "==> GeoClue: permitir el cliente gnssrtk"
if [ -f /etc/geoclue/geoclue.conf ] && ! grep -q 'gnssrtk' /etc/geoclue/geoclue.conf; then
    sed -i 's/^whitelist=.*/&;gnssrtk/' /etc/geoclue/geoclue.conf
    systemctl restart geoclue 2>/dev/null || true
fi

systemctl daemon-reload
systemctl enable --now gnssrtk

echo
echo "Listo.  Estado:  systemctl status gnssrtk"
echo "         App:     gnssrtk"
echo "         Logs:    ~/gnss-logs/<fecha-hora>/"
[ -x /usr/bin/rtkrcv ] || echo "Aviso: rtkrcv no está instalado (apt install rtklib) — el resto funciona igual."
