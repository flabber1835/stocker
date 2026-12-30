#!/bin/bash
# Invoked only inside the new WSL registration and its private network namespace.
set -euo pipefail
umask 077
ulimit -c 0
test "$(id -u)" = 0
test "$(awk 'NR>2 {print $1}' /proc/net/dev)" = 'lo:'
test ! -d /run/systemd/system
test ! -d /mnt/c/Windows
test ! -e /proc/sys/fs/binfmt_misc/WSLInterop
test "$(df -B1 --output=avail /var/tmp | tail -1)" -ge 32212254720
home=/home/stocker-testudo
test ! -e "$home"
test ! -L "$home"
cd /opt/aegis52
groupadd --gid 1003 stocker-testudo
useradd -M --home-dir "$home" --uid 1002 --gid 1003 --shell /bin/bash stocker-testudo
install -d -m700 -o 1002 -g 1003 "$home"
mv inputs kit.tar.gz worker.py "$home/"
cd "$home"
chown -R 1002:1003 inputs kit.tar.gz worker.py
exec /usr/bin/setpriv --reuid=1002 --regid=1003 --clear-groups --no-new-privs --bounding-set=-all \
    /usr/bin/env -i HOME="$home" PATH=/usr/bin:/bin LANG=C.UTF-8 /bin/bash -eu <<'DETACHED'
umask 077
kit="$HOME/testudo/release-0a1c5525d"
mkdir -p "$kit"
echo '225f554e3fae4a085926d32d1300cacc45cf927cf3983865c86ee4e68310a5ce  kit.tar.gz' | sha256sum --check --status
tar --no-same-owner -xzf kit.tar.gz -C "$kit"
test ! -e "$kit/rebuild/aegis_backup/archive_rehearsal.py"
mv worker.py "$kit/rebuild/aegis_backup/archive_rehearsal.py"
cd "$kit"
exec /usr/bin/env -i HOME="$HOME" PATH=/usr/bin:/bin LANG=C.UTF-8 OPENBLAS_NUM_THREADS=1 OMP_NUM_THREADS=1 \
    "$kit/.venv/bin/python" -IB "$kit/rebuild/aegis_backup/archive_rehearsal.py"
DETACHED
