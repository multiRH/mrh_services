# VM set-up

The same files run on a cloud VPS and on a local VM. The automated deploys need the one-time steps in
[Deployment set-up](deployment-setup.md) as well.

## Cloud VPS (public IP)

Sized for: 4 vCPU, 6 GB RAM, 400 GB SSD. Requirements:

- A **KVM** VM (`systemd-detect-virt` prints `kvm`); container VPS types (OpenVZ, LXC) cannot run Docker
  properly. `bootstrap-vm.sh` stops on those.
- **Ubuntu 24.04 LTS**, installed with your SSH key.
- Inbound ports 22, 80, 443 and 8883 open in the provider's firewall (22 only until Tailscale works), outbound UDP
  allowed (Tailscale).

```bash
git clone https://github.com/multiRH/mrh_services.git && cd mrh_services
sudo scripts/bootstrap-vm.sh          # Docker, ufw, swap, chrony, security updates, MQTT certificate timer
# log out and in again (docker group)

# DOMAIN: your domain, or the IP with dashes + .sslip.io, e.g. 203.0.113.5 ->
scripts/init-env.sh 203-0-113-5.sslip.io ops@example.org
docker compose up -d --build --wait
scripts/smoke-test.sh
```

Caddy gets Let's Encrypt certificates for `dashboard.`, `mlflow.` and `mqtt.` `<DOMAIN>` on the first start;
ports 80 and 443 must be reachable from the internet. With a real domain, point `*.your-domain` (or the three
names) to the VM's IP first.

`bootstrap-vm.sh` also adds a 4 GB swap file (if there is none), enables time sync (`chrony`: timestamps are the
data) and automatic security updates with a reboot at 04:00 when needed.

## Local VM

Same files, with Caddy's own certificate authority instead of Let's Encrypt. Any Linux VM with Docker Engine
works, including WSL 2 on Windows:

```bash
# Ubuntu (also in WSL 2 with systemd=true in /etc/wsl.conf)
sudo apt-get install -y docker.io docker-compose-v2 docker-buildx
sudo usermod -aG docker "$USER"       # then open a new shell

scripts/init-env.sh localhost        # also sets COMPOSE_FILE to add compose.local.yaml
docker compose up -d --build --wait
scripts/smoke-test.sh                # copies Caddy's root certificate to ./local-ca.crt
```

Open `https://dashboard.localhost` and `https://mlflow.localhost` and accept the certificate, or import
`local-ca.crt` into your browser's trusted roots.
