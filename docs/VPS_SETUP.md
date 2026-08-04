# VPS Setup Guide (Ubuntu 24.04)

Host-level preparation for a fresh Ubuntu 24.04 VPS, before any Claude X Bot
code touches it. This is infrastructure only - nothing here changes the
application; it gets the *server* ready for `docs/DEPLOYMENT.md` to take
over.

Run everything below as a user with `sudo`, over SSH, on a fresh VPS.

## Contents

- [1. Initial system update](#1-initial-system-update)
- [2. Required packages](#2-required-packages)
- [3. Create a deployment user](#3-create-a-deployment-user)
- [4. Install Docker](#4-install-docker)
- [5. Install Docker Compose](#5-install-docker-compose)
- [6. Firewall (UFW)](#6-firewall-ufw)
- [7. SSH hardening](#7-ssh-hardening)
- [8. Timezone](#8-timezone)
- [9. Automatic security updates](#9-automatic-security-updates)
- [10. Verify](#10-verify)

---

## 1. Initial system update

```bash
sudo apt update
sudo apt full-upgrade -y
sudo reboot
```

Reboot if the kernel was updated (check with `needrestart` after, see
[section 9](#9-automatic-security-updates)).

## 2. Required packages

```bash
sudo apt update
sudo apt install -y \
  ca-certificates \
  curl \
  gnupg \
  git \
  ufw \
  fail2ban \
  unattended-upgrades \
  jq \
  logrotate \
  cron
```

| Package | Why |
|---|---|
| `ca-certificates`, `curl`, `gnupg` | needed to add Docker's apt repository |
| `git` | `scripts/deploy.sh`/`update.sh` pull the repo |
| `ufw` | firewall (section 6) |
| `fail2ban` | bans IPs after repeated failed SSH attempts (section 7) |
| `unattended-upgrades` | automatic security patching (section 9) |
| `jq` | `scripts/healthcheck.sh` parses JSON API responses with it |
| `logrotate` | rotates Nginx's log files (see `logrotate/claude-x-bot-nginx`) |
| `cron` | schedules `scripts/backup.sh` and the Nginx TLS-reload job (docs/HTTPS.md) |

## 3. Create a deployment user

Don't run the app (or deploy as) `root`. Create a dedicated user with `sudo`
and Docker access:

```bash
sudo adduser deploy               # set a strong password when prompted
sudo usermod -aG sudo deploy
```

Copy your SSH public key to it so you can log in as `deploy` directly:

```bash
sudo rsync --archive --chown=deploy:deploy ~/.ssh /home/deploy
```

From here on, do everything as `deploy` (`su - deploy` or a fresh SSH
session logged in as `deploy`) - including the rest of this document.

## 4. Install Docker

Use Docker's official apt repository (the Ubuntu-provided `docker.io`
package lags behind and is missing the Compose plugin):

```bash
sudo install -m 0755 -d /etc/apt/keyrings
curl -fsSL https://download.docker.com/linux/ubuntu/gpg | sudo gpg --dearmor -o /etc/apt/keyrings/docker.gpg
sudo chmod a+r /etc/apt/keyrings/docker.gpg

echo \
  "deb [arch=$(dpkg --print-architecture) signed-by=/etc/apt/keyrings/docker.gpg] https://download.docker.com/linux/ubuntu \
  $(. /etc/os-release && echo "$VERSION_CODENAME") stable" | \
  sudo tee /etc/apt/sources.list.d/docker.list > /dev/null

sudo apt update
sudo apt install -y docker-ce docker-ce-cli containerd.io docker-buildx-plugin docker-compose-plugin
```

Let `deploy` run Docker without `sudo`:

```bash
sudo usermod -aG docker deploy
newgrp docker   # or log out/in for the group change to take effect
```

**Docker daemon log rotation** - by default the `json-file` log driver Docker
uses for container stdout/stderr can grow unbounded. Cap it at the daemon
level so every container (app, Nginx, Certbot) is covered without touching
any compose file:

```bash
sudo tee /etc/docker/daemon.json > /dev/null <<'EOF'
{
  "log-driver": "json-file",
  "log-opts": {
    "max-size": "10m",
    "max-file": "3"
  }
}
EOF
sudo systemctl restart docker
```

## 5. Install Docker Compose

Already installed above (`docker-compose-plugin` provides `docker compose`,
the plugin form used throughout this repo's scripts and docs - not the
standalone legacy `docker-compose` binary). Verify:

```bash
docker compose version
```

## 6. Firewall (UFW)

Default-deny inbound, explicitly allow only what's needed:

```bash
sudo ufw default deny incoming
sudo ufw default allow outgoing

sudo ufw allow 22/tcp comment 'SSH'
sudo ufw allow 80/tcp comment 'HTTP (ACME challenge + redirect to HTTPS)'
sudo ufw allow 443/tcp comment 'HTTPS'

sudo ufw enable
sudo ufw status verbose
```

### Open ports

| Port | Protocol | Purpose | Exposed to |
|---|---|---|---|
| 22 | TCP | SSH | Internet (consider restricting to your IP - see [section 7](#7-ssh-hardening)) |
| 80 | TCP | Nginx: ACME challenge + redirect to HTTPS | Internet |
| 443 | TCP | Nginx: the application, over TLS | Internet |
| 8000 | TCP | FastAPI app (direct) | **Loopback only** - `docker-compose.prod.yml` publishes it as `127.0.0.1:8000:8000`, never opened in UFW, not reachable from outside the host |

Do not open 8000 in UFW - the app is only meant to be reached through Nginx.
The loopback-only Docker port mapping exists purely so an operator logged
into the VPS itself can debug with `curl 127.0.0.1:8000/...` directly.

If you changed the SSH port (below), allow that port instead of 22 *before*
denying 22, and confirm your current session survives before closing it.

## 7. SSH hardening

Edit `/etc/ssh/sshd_config` (or drop a file in `/etc/ssh/sshd_config.d/`):

```bash
sudo tee /etc/ssh/sshd_config.d/99-claude-x-bot-hardening.conf > /dev/null <<'EOF'
PermitRootLogin no
PasswordAuthentication no
KbdInteractiveAuthentication no
X11Forwarding no
MaxAuthTries 3
AllowUsers deploy
EOF
sudo sshd -t          # validate before restarting - a bad config here can lock you out
sudo systemctl restart ssh
```

**Before closing your current session**, open a *second* terminal and
confirm you can still SSH in as `deploy` with your key. Only proceed once
that's confirmed.

`fail2ban` (installed in [section 2](#2-required-packages)) is enabled by
default on Ubuntu and already watches `sshd` out of the box - confirm with
`sudo fail2ban-client status sshd`.

Optional, if you want to reduce automated scanning noise further: move SSH
off port 22 (`Port 2222` in the same drop-in file, `sudo ufw allow
2222/tcp`, remove the port-22 UFW rule only after confirming the new port
works). Not required, and changing it means updating every place you SSH in
from - treat it as optional hardening, not a substitute for key-only auth.

## 8. Timezone

Set the host to UTC - every timestamp in this app (logs, the dashboard, the
Monitoring page) is UTC, and matching the host avoids confusing yourself
when correlating `journalctl`/cron timestamps against the app's own logs:

```bash
sudo timedatectl set-timezone UTC
timedatectl
```

## 9. Automatic security updates

`unattended-upgrades` (installed above) applies security patches
automatically:

```bash
sudo dpkg-reconfigure --priority=low unattended-upgrades   # answer "Yes"
```

Confirm `/etc/apt/apt.conf.d/20auto-upgrades` has both lines enabled:

```
APT::Periodic::Update-Package-Lists "1";
APT::Periodic::Unattended-Upgrade "1";
```

By default this only installs *security* updates, not every package
upgrade - appropriate for a server you don't want rebooting itself onto
untested package versions. If `/etc/apt/apt.conf.d/50unattended-upgrades`
has `Unattended-Upgrade::Automatic-Reboot` commented out, a kernel security
update will patch itself in but wait for you to reboot - check for pending
reboots with:

```bash
[ -f /var/run/reboot-required ] && echo "reboot required"
```

Consider adding a low-traffic maintenance-window cron job to reboot
automatically if you'd rather not check manually - this repo does not
prescribe one, since "acceptable downtime window" is specific to your
deployment.

## 10. Verify

Before moving on to `docs/DEPLOYMENT.md`:

```bash
docker run --rm hello-world       # Docker works
docker compose version            # Compose plugin present
sudo ufw status verbose           # only 22/80/443 allowed in
sudo sshd -t && echo "sshd config OK"
timedatectl | grep "Time zone"    # UTC
systemctl status unattended-upgrades --no-pager
whoami                            # should be "deploy", not "root"
groups | grep docker              # deploy is in the docker group
```

Once all of the above look right, continue with
[docs/DEPLOYMENT.md](DEPLOYMENT.md) to clone the repo and bring up the
stack, then [docs/PRODUCTION_CHECKLIST.md](PRODUCTION_CHECKLIST.md) before
calling the launch done.
