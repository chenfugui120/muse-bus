#!/bin/bash
set -euo pipefail
BASE_DIR="$(cd -- "$(dirname -- "$0")" && pwd)"
install -d -o root -g root -m 0755 /opt/muse-bus /etc/muse-bus
if ! id musebus >/dev/null 2>&1; then useradd --system --home-dir /var/lib/muse-bus --shell /usr/sbin/nologin musebus; fi
install -d -o musebus -g musebus -m 0750 /var/lib/muse-bus
install -o root -g root -m 0644 "$BASE_DIR/muse_bus.py" /opt/muse-bus/muse_bus.py
install -o root -g root -m 0755 "$BASE_DIR/bus-client.sh" /opt/muse-bus/bus-client.sh
if [ ! -s /etc/muse-bus/token ]; then
  umask 077
  python3 -c 'import secrets; print(secrets.token_urlsafe(32))' > /etc/muse-bus/token
fi
chown root:musebus /etc/muse-bus/token
chmod 0640 /etc/muse-bus/token
if [ ! -e /etc/muse-bus/env ]; then
  printf 'MUSE_BUS_HOST=127.0.0.1\nMUSE_BUS_PORT=8765\nMUSE_BUS_DB=/var/lib/muse-bus/tasks.sqlite3\n' > /etc/muse-bus/env
  chmod 0644 /etc/muse-bus/env
fi
install -o root -g root -m 0644 "$BASE_DIR/muse-bus.service" /etc/systemd/system/muse-bus.service
systemctl daemon-reload
systemctl enable --now muse-bus.service
for i in {1..20}; do
  if curl -fsS http://127.0.0.1:8765/health; then echo; exit 0; fi
  sleep 1
done
echo 'Health check failed; inspect: systemctl status muse-bus.service' >&2
exit 1
