#!/bin/sh
# Builds furiphone-gnss-rtk_<version>_arm64.deb
#   BIN=/path/to/gnssmeas   use a prebuilt binary instead of cross-compiling
#   SYSROOT=/path           arm64 sysroot with glib + gbinder (cross builds)
set -eu

VERSION=${VERSION:-1.0.0}
ROOT=$(CDPATH= cd -- "$(dirname -- "$0")" && pwd)
OUT=${OUT:-$ROOT/furiphone-gnss-rtk_${VERSION}_arm64.deb}
BUILD=$ROOT/build/deb
SYSROOT=${SYSROOT:-/tmp/sysroot}

rm -rf "$BUILD"
mkdir -p "$BUILD/DEBIAN" "$BUILD/usr/lib/gnssrtk" "$BUILD/usr/bin" \
         "$BUILD/usr/lib/systemd/system" "$BUILD/usr/share/applications" \
         "$BUILD/etc/gnssrtk"

if [ -n "${BIN:-}" ]; then
    install -m 755 "$BIN" "$BUILD/usr/lib/gnssrtk/gnssmeas"
else
    aarch64-linux-gnu-gcc -O2 -o "$BUILD/usr/lib/gnssrtk/gnssmeas" "$ROOT/src/gnssmeas.c" \
        -I"$SYSROOT/usr/include/glib-2.0" \
        -I"$SYSROOT/usr/lib/aarch64-linux-gnu/glib-2.0/include" \
        -I"$SYSROOT/usr/include/gbinder" -I"$SYSROOT/usr/include/gutil" \
        -L"$SYSROOT/usr/lib/aarch64-linux-gnu" \
        -Wl,-rpath-link,"$SYSROOT/usr/lib/aarch64-linux-gnu" \
        -lgbinder -lglib-2.0
fi

install -m 644 "$ROOT/src/gnssd.py" "$ROOT/src/rtcm.py" "$ROOT/src/gnssrtk.py" \
    "$BUILD/usr/lib/gnssrtk/"

printf '#!/bin/sh\nexec /usr/bin/python3 /usr/lib/gnssrtk/gnssd.py "$@"\n' > "$BUILD/usr/bin/gnssd"
printf '#!/bin/sh\nexec /usr/bin/python3 /usr/lib/gnssrtk/gnssrtk.py "$@"\n' > "$BUILD/usr/bin/gnssrtk"
chmod 755 "$BUILD/usr/bin/gnssd" "$BUILD/usr/bin/gnssrtk"

install -m 644 "$ROOT/debian/gnssrtk.service" "$BUILD/usr/lib/systemd/system/gnssrtk.service"
install -m 644 "$ROOT/desktop/gnssrtk.desktop" "$BUILD/usr/share/applications/gnssrtk.desktop"

sed "s/^Version:.*/Version: $VERSION/" "$ROOT/debian/control" > "$BUILD/DEBIAN/control"
SIZE=$(du -sk --exclude=DEBIAN "$BUILD" | cut -f1)
printf 'Installed-Size: %s\n' "$SIZE" >> "$BUILD/DEBIAN/control"
install -m 755 "$ROOT/debian/postinst" "$BUILD/DEBIAN/postinst"
install -m 755 "$ROOT/debian/prerm" "$BUILD/DEBIAN/prerm"
install -m 755 "$ROOT/debian/postrm" "$BUILD/DEBIAN/postrm"

( cd "$BUILD" && find usr etc -type f | sed 's|^\./||' | xargs md5sum > DEBIAN/md5sums )

( cd "$BUILD/DEBIAN" && tar --owner=0 --group=0 -czf ../../control.tar.gz . )
( cd "$BUILD" && tar --owner=0 --group=0 --exclude=./DEBIAN -czf ../data.tar.gz . )
( cd "$BUILD" && printf '2.0\n' > ../debian-binary )
( cd "$BUILD/.." && rm -f "$OUT" && ar rcD "$OUT" debian-binary control.tar.gz data.tar.gz )

echo "built: $OUT"
