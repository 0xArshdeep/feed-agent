#!/bin/sh
# Install or update feed-agent on an Ubuntu host. Run as root:
#   sh setup.sh <release-tag>
# Idempotent. Writes no secrets: credential files are created empty for the operator.
set -eu

TAG="${1:?usage: setup.sh <release-tag>}"
REPO_URL="https://github.com/0xArshdeep/feed-agent.git"
APP=/opt/feed-agent
CONF=/etc/feed-agent
UV_VERSION=0.13.10
export UV_PYTHON_INSTALL_DIR=/opt/uv-python
export UV_PYTHON_PREFERENCE=only-managed

[ "$(id -u)" -eq 0 ] || { echo "run as root" >&2; exit 1; }

echo "== packages and automatic security updates"
apt-get update -q
DEBIAN_FRONTEND=noninteractive apt-get install -yq git curl ca-certificates unattended-upgrades
printf 'APT::Periodic::Update-Package-Lists "1";\nAPT::Periodic::Unattended-Upgrade "1";\n' \
  > /etc/apt/apt.conf.d/20auto-upgrades

echo "== ssh: keys only"
cat > /etc/ssh/sshd_config.d/60-feed-agent.conf <<'SSH'
PasswordAuthentication no
KbdInteractiveAuthentication no
PermitRootLogin prohibit-password
SSH
systemctl reload ssh 2>/dev/null || systemctl reload sshd

echo "== service user"
id feed-agent >/dev/null 2>&1 || \
  useradd --system --home-dir /var/lib/feed-agent --no-create-home --shell /usr/sbin/nologin feed-agent

echo "== uv $UV_VERSION"
if ! /usr/local/bin/uv --version 2>/dev/null | grep -q "uv $UV_VERSION"; then
  tmp=$(mktemp -d)
  base="https://github.com/astral-sh/uv/releases/download/$UV_VERSION"
  file="uv-$(uname -m)-unknown-linux-gnu.tar.gz"
  curl -fsSL -o "$tmp/$file" "$base/$file"
  curl -fsSL -o "$tmp/$file.sha256" "$base/$file.sha256"
  (cd "$tmp" && sha256sum -c "$file.sha256")
  tar -xzf "$tmp/$file" -C "$tmp"
  install -m 0755 "$tmp"/uv-*/uv /usr/local/bin/uv
  rm -rf "$tmp"
fi

echo "== pause the schedule while files change"
timer_was_active=0
if systemctl is-active --quiet feed-agent.timer; then
  timer_was_active=1
  systemctl stop feed-agent.timer
fi
restore_timer() {
  if [ "$timer_was_active" -eq 1 ]; then systemctl start feed-agent.timer; fi
}
trap restore_timer EXIT
# A oneshot run shows as "activating" until it exits; wait for any run in progress.
while :; do
  state=$(systemctl show -p ActiveState --value feed-agent.service 2>/dev/null || true)
  case "$state" in activating|active|deactivating|reloading) sleep 10 ;; *) break ;; esac
done

echo "== code at $TAG (root-owned, read-only to the service)"
if [ ! -d "$APP/.git" ]; then
  git clone --quiet "$REPO_URL" "$APP"
fi
git -C "$APP" fetch --quiet --tags origin
git -C "$APP" -c advice.detachedHead=false checkout --quiet "refs/tags/$TAG"
(cd "$APP" && /usr/local/bin/uv sync --frozen --no-dev --quiet)
chown -R root:root "$APP" "$UV_PYTHON_INSTALL_DIR"
chmod -R go-w "$APP" "$UV_PYTHON_INSTALL_DIR"

echo "== host config in $CONF"
install -d -m 0750 -o root -g feed-agent "$CONF"
install -d -m 0700 -o root -g root "$CONF/credentials"
[ -f "$CONF/feed-agent.env" ] || \
  printf 'FEED_AGENT_EMAIL_TO=\n' > "$CONF/feed-agent.env"
chmod 0640 "$CONF/feed-agent.env"; chown root:feed-agent "$CONF/feed-agent.env"
for name in anthropic_api_key resend_api_key; do
  [ -f "$CONF/credentials/$name" ] || install -m 0600 -o root -g root /dev/null "$CONF/credentials/$name"
done
[ -f "$CONF/topics.local.md" ] || install -m 0640 -o root -g feed-agent /dev/null "$CONF/topics.local.md"

echo "== systemd units"
install -m 0644 "$APP/deploy/feed-agent.service" /etc/systemd/system/feed-agent.service
install -m 0644 "$APP/deploy/feed-agent.timer" /etc/systemd/system/feed-agent.timer
install -m 0644 "$APP/deploy/feed-agent.tmpfiles" /etc/tmpfiles.d/feed-agent.conf
systemctl daemon-reload
systemd-tmpfiles --create /etc/tmpfiles.d/feed-agent.conf 2>/dev/null || true
systemctl enable feed-agent.timer >/dev/null

echo
if [ "$timer_was_active" -eq 1 ]; then echo "Timer was active and is restarted on exit."; fi
echo "Installed $TAG. Before the first run, fill in (see deploy/README.md):"
echo "  $CONF/credentials/anthropic_api_key, $CONF/credentials/resend_api_key"
echo "  $CONF/feed-agent.env (FEED_AGENT_EMAIL_TO), $CONF/topics.local.md (optional)"
echo "Then: systemctl start feed-agent.timer && systemctl start feed-agent.service"
