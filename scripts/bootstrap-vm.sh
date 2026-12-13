#!/usr/bin/env bash
# Prepare a fresh Ubuntu/Debian VM (run once with sudo, from the repo folder):
# Docker Engine and the compose plugin, a firewall that only opens SSH, HTTP(S) and MQTTS, a swap file, time
# sync, automatic security updates, and a weekly timer that reloads the MQTT certificate.
#   sudo scripts/bootstrap-vm.sh [USER]   # USER is added to the docker group
set -euo pipefail
repo=$(cd "$(dirname "$0")/.." && pwd)
user=${1:-${SUDO_USER:-}}

virt=$(systemd-detect-virt || true)
case $virt in
    openvz|lxc|lxc-libvirt) echo "this is a $virt container VPS: Docker needs a KVM (full) VM" >&2; exit 1 ;;
    *) echo "virtualisation: ${virt:-none}" ;;
esac

apt-get update
apt-get install -y docker.io docker-compose-v2 docker-buildx ufw openssl chrony unattended-upgrades
systemctl enable --now docker chrony
[[ -n $user ]] && usermod -aG docker "$user"

# Security updates every day; reboot at 04:00 if a kernel update needs it (restart policies bring the stack back).
cat > /etc/apt/apt.conf.d/52mrh-unattended <<CONF
Unattended-Upgrade::Automatic-Reboot "true";
Unattended-Upgrade::Automatic-Reboot-Time "04:00";
CONF
dpkg-reconfigure -f noninteractive unattended-upgrades

# 4 GB swap as a safety net for a small VPS (only if there is none).
if ! swapon --show | grep -q .; then
    fallocate -l 4G /swapfile && chmod 600 /swapfile && mkswap /swapfile && swapon /swapfile
    grep -q '^/swapfile' /etc/fstab || echo '/swapfile none swap sw 0 0' >> /etc/fstab
    sysctl -w vm.swappiness=10 && echo 'vm.swappiness=10' > /etc/sysctl.d/90-mrh-swap.conf
fi

ufw default deny incoming
ufw default allow outgoing
ufw allow OpenSSH          # closed to the internet later, once Tailscale works (docs/deployment-setup.md)
ufw allow 80/tcp
ufw allow 443/tcp
ufw allow 8883/tcp
ufw --force enable
# Note: ports published by Docker bypass ufw; compose.yaml publishes only 80, 443 and 8883.

cat > /etc/systemd/system/mrh-mqtt-cert.service <<UNIT
[Unit]
Description=Reload the MQTT certificate of the mrh stack
[Service]
Type=oneshot
ExecStart=$repo/scripts/reload-mqtt-cert.sh
UNIT
cat > /etc/systemd/system/mrh-mqtt-cert.timer <<UNIT
[Unit]
Description=Weekly reload of the MQTT certificate
[Timer]
OnCalendar=weekly
Persistent=true
[Install]
WantedBy=timers.target
UNIT
systemctl daemon-reload
systemctl enable --now mrh-mqtt-cert.timer
echo "done; log out and in again so that '$user' can use docker without sudo"
