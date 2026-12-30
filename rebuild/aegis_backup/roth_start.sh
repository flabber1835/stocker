#!/bin/bash
# Fixed bootstrap, invoked in a fresh network and mount namespace.
set -euo pipefail
set -o noclobber
umask 077
ulimit -c 0
test "$#" = 1
case "$1" in initialize|verify) ;; *) exit 1 ;; esac
test "$(id -u)" = 0
test "$(awk 'NR>2 {print $1}' /proc/net/dev)" = 'lo:'
test ! -d /run/systemd/system
test ! -d /mnt/c/Windows
awk '$5 ~ /^\/mnt\/[a-z]($|\/)/ { exit 1 }' /proc/self/mountinfo
test ! -e /proc/sys/fs/binfmt_misc/WSLInterop
test "$(df -B1 --output=avail /var/tmp | tail -1)" -ge 32212254720
home=/home/stocker-testudo
kit=$home/testudo/release-0a1c5525d
proof=/etc/aegis-roth54.sha256
cd /opt/aegis54
test "$(stat -c %u:%g:%a .)" = 0:0:700

as_user() {
    /usr/bin/setpriv --reuid=1002 --regid=1003 --clear-groups --no-new-privs --bounding-set=-all \
        /usr/bin/env -i HOME="$home" PATH=/usr/bin:/bin LANG=C.UTF-8 OPENBLAS_NUM_THREADS=1 OMP_NUM_THREADS=1 "$@"
}

if test "$1" = initialize; then
    for file in "$home" "$proof" kit.sha256; do
        test ! -e "$file"
        test ! -L "$file"
    done
    groupadd --gid 1003 stocker-testudo
    useradd -M --home-dir "$home" --uid 1002 --gid 1003 --shell /bin/bash stocker-testudo
    install -d -m700 -o 1002 -g 1003 "$home"
    mv inputs kit.tar.gz roth_guest.py "$home/"
    chown -R 1002:1003 "$home/inputs" "$home/kit.tar.gz" "$home/roth_guest.py"
    as_user /bin/bash -eu <<'PREPARE'
cd "$HOME"
echo '225f554e3fae4a085926d32d1300cacc45cf927cf3983865c86ee4e68310a5ce  kit.tar.gz' | sha256sum --check --status
kit="$HOME/testudo/release-0a1c5525d"
mkdir -p "$kit"
tar --no-same-owner -xzf kit.tar.gz -C "$kit"
test ! -e "$kit/rebuild/aegis_backup/roth_guest.py"
mv roth_guest.py "$kit/rebuild/aegis_backup/"
PREPARE
else
    test "$(stat -c %u:%g:%a:%s "$proof")" = 0:0:644:65
    test "$(stat -c %u:%g:%a:%s kit.sha256)" = 0:0:600:65
    test "$(stat -c %u:%g:%a:%h "$home/kit.tar.gz")" = 1002:1003:600:1
    echo "225f554e3fae4a085926d32d1300cacc45cf927cf3983865c86ee4e68310a5ce  $home/kit.tar.gz" |
        as_user /usr/bin/sha256sum --check --status
fi

test "$(id -u stocker-testudo):$(id -g stocker-testudo)" = 1002:1003
test "$(stat -c %u:%g:%a "$home")" = 1002:1003:700
# Check installed code and runtime before executing them, independent of the
# market proof. Only the first, authenticated extraction may create this pin.
runtime=$(as_user /usr/bin/tar --format=gnu --sort=name --numeric-owner -cf - -C "$kit" . | sha256sum | cut -d' ' -f1)
if test "$1" = initialize; then
    printf '%s\n' "$runtime" > kit.sha256
fi
printf '%s\n' "$runtime" | cmp -s - kit.sha256
cd "$kit"
report=$(as_user "$kit/.venv/bin/python" -IB "$kit/rebuild/aegis_backup/roth_guest.py" "$1") || {
    printf '%s\n' "$report"
    exit 1
}
digest=$(as_user /bin/bash -eu <<'READ_PROOF'
cd "$HOME"
file=.roth-market.sha256
test "$(stat -c %u:%g:%a:%h:%s "$file")" = 1002:1003:600:1:65
test -f "$file" && test ! -L "$file" || exit 1
LC_ALL=C grep -xE '[0-9a-f]{64}' "$file"
READ_PROOF
)
if test "$1" = initialize; then
    printf '%s\n' "$digest" > "$proof"
    chmod 644 "$proof"
    sync -f "$proof"
fi
printf '%s\n' "$digest" | cmp -s - "$proof"
printf '%s\n' "$report"
