# Deployment set-up (one-time, manual)

The automated pipeline (merge → images on GHCR → deploy to the local VM and the cloud VPS) needs accounts, keys and
settings that only an administrator can create. Do these steps once, in order. The design is described in
`CLAUDE.md` ("CI/CD and deployment"). Scripts and workflows named below arrive with the Phase 1 branch.

Placeholders: `<tailnet>` is your Tailscale tailnet name; machine names are `mrh-vps` and `mrh-local`.

## 1. Tailscale

1. Create a Tailscale account for the team (sign in with the organisation's identity provider) and check the
   plan's user and device limits.
2. **Access controls:** replace the policy with [`tailscale/policy.hujson`](https://github.com/multiRH/mrh_services/blob/main/tailscale/policy.hujson) and save.
   Tailscale runs the `tests` in the file and refuses the policy if they fail.
3. **DNS:** keep MagicDNS on, so machines are reachable as `mrh-vps.<tailnet>.ts.net`.
4. **OAuth client for CI** (Settings → OAuth clients; newer consoles call these *trust credentials*):
   scope *Auth keys: write*, tag `tag:ci`. Copy the client ID and secret for step 4.
5. **Auth key for each machine** (Settings → Keys → Generate auth key): tag `tag:deploy`, pre-approved,
   not ephemeral, not reusable. One key per machine; it is used once in step 2.

## 2. Each machine (cloud VPS and local VM)

Ubuntu 24.04+ (local VM: also WSL 2, with `systemd=true` in `/etc/wsl.conf`).

```bash
# Tailscale (tagged machines never expire)
curl -fsSL https://tailscale.com/install.sh | sh
sudo tailscale up --auth-key=<auth-key-from-1.5> --hostname=mrh-vps    # mrh-local on the local VM

# Deploy user, repo and stack configuration
sudo useradd --create-home --shell /bin/bash deploy
sudo git clone https://github.com/multiRH/mrh_services.git /opt/mrh_services
sudo chown -R deploy: /opt/mrh_services
sudo /opt/mrh_services/scripts/bootstrap-vm.sh deploy         # Docker, firewall, cert timer (Phase 1)
sudo -iu deploy /opt/mrh_services/scripts/init-env.sh <ip-with-dashes>.sslip.io <ops-email>   # local VM: localhost
```

The `deploy` user is in the `docker` group, which is root-equivalent on that machine: its SSH key is limited to
`deploy.sh` in step 3 for that reason. Keep a copy of `.env` in your password manager; it never leaves the machine.

**Private images:** create a GitHub *personal access token (classic)* with only `read:packages` (GHCR does not
accept fine-grained tokens), preferably on a bot account, and log in once as `deploy`:

```bash
sudo -iu deploy sh -c 'echo <token> | docker login ghcr.io -u <github-user> --password-stdin'
```

**Cloud VPS only, close public SSH** after checking that `ssh <admin>@mrh-vps.<tailnet>.ts.net` works over
Tailscale:

```bash
sudo ufw allow in on tailscale0 to any port 22 proto tcp
sudo ufw delete allow OpenSSH
```

Also remove port 22 from the provider's firewall. Keep the provider's web console as break-glass access.

## 3. Deploy keys (one per machine)

On your own computer:

```bash
ssh-keygen -t ed25519 -N "" -C gha-deploy-production -f deploy_production   # deploy_local for the local VM
```

On the machine, add the public key to `/home/deploy/.ssh/authorized_keys` (mode 600) with a forced command, so the
key can only run the deploy script, whatever the client asks for:

```text
restrict,command="/opt/mrh_services/scripts/deploy.sh" ssh-ed25519 AAAA... gha-deploy-production
```

`deploy.sh` reads the commit SHA from `SSH_ORIGINAL_COMMAND` and accepts only a 40-character hex SHA.

Pin the machine's host key: on the machine, `cat /etc/ssh/ssh_host_ed25519_key.pub`, and prefix the line with its
Tailscale name, e.g. `mrh-vps.<tailnet>.ts.net ssh-ed25519 AAAA...`. This line is the `DEPLOY_KNOWN_HOSTS` secret.

Delete the private key files from your computer once they are stored in GitHub (step 4).

## 4. GitHub: `multiRH/mrh_services`

**Repository secrets** (Settings → Secrets and variables → Actions):

| Secret | Value |
| --- | --- |
| `TS_OAUTH_CLIENT_ID` | OAuth client ID from 1.4 |
| `TS_OAUTH_SECRET` | OAuth client secret from 1.4 |

**Environments** (Settings → Environments): create `production` and `local`. For each: *Deployment branches and
tags* → selected branches → `main` only. Optionally add yourself as a *required reviewer* on `production`.
Environment secrets:

| Secret | `production` | `local` |
| --- | --- | --- |
| `DEPLOY_HOST` | `mrh-vps.<tailnet>.ts.net` | `mrh-local.<tailnet>.ts.net` |
| `DEPLOY_SSH_KEY` | contents of `deploy_production` | contents of `deploy_local` |
| `DEPLOY_KNOWN_HOSTS` | host key line from step 3 | host key line from step 3 |

**Branch protection** (Settings → Rules → Rulesets, target `main`): require a pull request and the CI status checks
(added with the Phase 1 workflows), block force pushes.

## 5. GitHub: project repos (e.g. `multiRH/aq_forecasting`)

1. **Images:** the project's workflow pushes `ghcr.io/multirh/<project>-api` with `GITHUB_TOKEN`. After the first
   push, open the package (organisation → Packages) and check:
   - *Visibility:* **private** (the model is inside the image).
   - *Manage Actions access:* add `multiRH/mrh_services` with **Read**, so its CI smoke test can pull the image.
2. **Tag-bump PRs into `mrh_services`:** create an organisation GitHub App (e.g. `mrh-deploy-bot`) with repository
   permissions *Contents: read and write* and *Pull requests: read and write*, no webhook. Install it on
   `mrh_services` only. In each project repo, store its App ID as variable `BOT_APP_ID` and a generated private key
   as secret `BOT_PRIVATE_KEY`; the workflow uses `actions/create-github-app-token` to open the PR.

## 6. Check

When Phase 1 is merged, the first deploy runs by itself. To test the path before that, from a tailnet machine:

```bash
ssh -i deploy_production deploy@mrh-vps.<tailnet>.ts.net 0000000000000000000000000000000000000000
```

It must run `deploy.sh` (and refuse the fake SHA), never open a shell.
