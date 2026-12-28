# hsb8 container stack — the compose spec, authored in Nix (OPS-116).
#
# Replaces hosts/hsb8/docker/docker-compose.yml. Rendered into the closure and
# reconciled at switch by modules/shared/compose-stack, so a resolver-policy
# change can no longer strand a running container (OPS-113).
#
# 🔴 `dns` / `dns_search` MUST NOT appear here — the module injects them from
# config.networking.nameservers into every network_mode: host service.
#
# 🔴 project is "docker", not "hsb8". Zero relative paths, so no projectDirectory
# is needed. The NIX-237 cutover is done — the live homeassistant/mosquitto come
# from this stack with the /srv/hsb8 mounts.
#
# Verify any change with:
#   nix shell nixpkgs#yq-go -c ./tests/compose_stack_gate.py hsb8
# Incident-history comments carried over from the retired yml (OPS-127).
#
# Dropped (now supplied by the composeStack module):
#   pharos-beacon.dns = ['127.0.0.1', '1.1.1.1']
#   pharos-beacon.dns_search = ['local']
#   homeassistant.dns = ['127.0.0.1', '1.1.1.1']
#   homeassistant.dns_search = ['local']
#   x-host-dns (anchor)
#   x-host-dns-search (anchor)

# ── carried from the retired docker-compose.yml ──
# hsb8 docker services.
# fleetcom-agent migrated from /opt/fleetcom-agent/ on 2026-04-19 (NIX-82).
# homeassistant/mosquitto/watchtower migrated from /home/gb/docker/ (NIX-230,
# NIX-234) — same container names + project so bosun wiring keeps working.
#
# The NIX-237 cutover is DONE: the live homeassistant/mosquitto containers are
# created from THIS file, with the /srv/hsb8 mounts NIX-236 moved them to.
# Verified on the host 2026-07-31 (compose project_dir + config_files labels).
# The former cutover guard is removed rather than kept as history — it outlived
# the condition it described by long enough to mislead: reading it during the
# OPS-113 sweep caused homeassistant to be skipped on this host, leaving it the
# only host-network container in the fleet still on an inherited resolver.
#
{
  services = {
    # Pharos beacon (PHAROS-6) — reports this host's status + nix freshness to
    # pharosd (csb1) every 60s; succeeds the FleetCom bosun agent above.
    pharos-beacon = {
      image = "ghcr.io/inspr-at/pharos/pharosd:261222071525.0.0@sha256:7e6ef67f28969285efd40380b2382492677b5b61676f1d566423fd6092e82143";
      container_name = "pharos-beacon";
      restart = "unless-stopped";
      init = true;
      read_only = true;
      cap_drop = [
        "ALL"
      ];
      security_opt = [
        "no-new-privileges:true"
      ];
      pids_limit = 64;
      mem_limit = "256m";
      cpus = "0.5";
      tmpfs = [
        "/tmp:rw,noexec,nosuid,nodev,size=32m,mode=1777"
      ];
      network_mode = "host";
      user = "1000:1000";
      entrypoint = [
        "/usr/local/bin/pharos-beacon"
      ];
      env_file = [
        "/run/agenix/pharos-beacon-hsb8-env"
      ];
      environment = [
        "PHAROS_URL=http://100.64.0.4:8088"
        "PHAROS_INTERVAL=60"
        "PHAROS_HOSTNAME=hsb8"
        "PHAROS_PREFERENCES_FILE=/etc/pharos/host-preferences.json"
        "PHAROS_CURRENT_KERNEL_MODULES_DIR=/host/run/current-system/kernel-modules/lib/modules"
        "PHAROS_NIX_DEPLOYMENT_EVIDENCE_FILE=/host/pharos-deployment/evidence.json"
        "PHAROS_NIXCFG_REMOTE_URL=https://github.com/markus-barta/nixcfg.git"
        "PHAROS_NIXCFG_REMOTE_REF=refs/heads/main"
        "PHAROS_NIXPKGS_REMOTE_URL=https://github.com/NixOS/nixpkgs.git"
        "NIXCFG_DIR=/nixcfg"
        "GIT_CONFIG_COUNT=1"
        "GIT_CONFIG_KEY_0=safe.directory"
        "GIT_CONFIG_VALUE_0=/nixcfg"
        # OPS-53: read the restic status file for backup posture reporting
        "PHAROS_BACKUP_MODE=status-file"
        "PHAROS_BACKUP_STATUS_FILE=/pharos-backup-status/restic-cron-hetzner.json"
      ];
      volumes = [
        "/home/mba/Code/nixcfg:/nixcfg:ro"
        "/run/pharos-deployment:/host/pharos-deployment:ro" # OPS-186: directory, not the file — see flake.nix activation script
        "/etc/NIXOS:/etc/NIXOS:ro"
        "/run/pharos-preferences:/etc/pharos:ro"
        "/run/current-system/kernel-modules/lib/modules:/host/run/current-system/kernel-modules/lib/modules:ro"
        # PHAROS-341: the next boot's kernel. Directories at their own paths, so later generations are visible.
        "/nix/var/nix/profiles:/nix/var/nix/profiles:ro"
        "/nix/store:/nix/store:ro"
        "/var/lib/hsb8-docker/pharos-backup-status:/pharos-backup-status:ro"
      ];
      labels = [
        "com.centurylinklabs.watchtower.enable=false"
        "com.centurylinklabs.watchtower.scope=weekly"
      ];
    };
    # hsb8-home — HostDash service landing page for this host. Static HTML/CSS/JS
    # served by nginx on :80, built from markus-barta/hostdash via Nix and mounted
    # read-only from /etc.
    hsb8-home = {
      image = "nginx:alpine";
      container_name = "hsb8-home";
      restart = "unless-stopped";
      extra_hosts = [ "host.docker.internal:host-gateway" ];
      ports = [
        "80:80"
        # OPS-506: hausnetz, on the LAN and the tailnet address only; never a wildcard.
        # ../hausnetz.nix sets net.ipv4.ip_nonlocal_bind = 1: a tailnet address that is
        # still missing at boot must not take this container (the LAN page) down.
        "192.168.1.100:8378:8378"
        "100.64.0.3:8378:8378"
      ];
      environment = [
        "TZ=Europe/Vienna"
      ];
      volumes = [
        "/etc/hostdash/hsb8/share/hostdash-hsb8:/usr/share/nginx/html:ro"
        # Outside the immutable app root; nginx aliases it at /status/.
        "/var/lib/hostdash-status:/srv/hostdash-status:ro"
        "/etc/hostdash-nginx.conf:/etc/nginx/conf.d/default.conf:ro"
        "/var/lib/strom:/srv/strom:ro"
        "/etc/hsb8-home-strom.conf:/etc/nginx/hostdash-extra/strom.conf:ro"
        # OPS-506: a server block of its own belongs at http scope, outside HostDash's location include.
        "/etc/hsb8-home-hausnetz.conf:/etc/nginx/conf.d/hausnetz.conf:ro"
      ];
      labels = [
        "com.centurylinklabs.watchtower.enable=true"
        "com.centurylinklabs.watchtower.scope=weekly"
      ];
    };
    homeassistant = {
      container_name = "homeassistant";
      image = "ghcr.io/home-assistant/home-assistant:stable";
      restart = "unless-stopped";
      network_mode = "host";
      privileged = true;
      cap_add = [
        "NET_ADMIN"
        "NET_RAW"
      ];
      environment = [
        "TZ=Europe/Vienna"
      ];
      volumes = [
        "/srv/hsb8/mounts/homeassistant:/config"
        "/run/dbus:/run/dbus:rw"
        "/sys/class/bluetooth:/sys/class/bluetooth:ro"
      ];
      depends_on = [
        "mosquitto"
      ];
      labels = [
        "com.centurylinklabs.watchtower.scope=weekly"
      ];
    };
    mosquitto = {
      container_name = "mosquitto";
      image = "eclipse-mosquitto:latest";
      restart = "unless-stopped";
      ports = [
        "1883:1883"
      ];
      volumes = [
        "/srv/hsb8/mounts/mosquitto/config:/mosquitto/config"
        "/srv/hsb8/mounts/mosquitto/data:/mosquitto/data"
        "/srv/hsb8/mounts/mosquitto/log:/mosquitto/log"
      ];
      labels = [
        "com.centurylinklabs.watchtower.scope=weekly"
      ];
    };
    # OPS-1126: picture page for an e-paper frame and the pixel displays in this LAN. MQTT only to read values
    # (OPS-1159, below), without a login, hence no env file. RUNBOOK § pixdcon.
    pixdcon = {
      # The pin; newer than hsb1's since PIXD-225. The weekly update can only fetch this digest again; a new
      # image needs a PR. Way back: the previous generation, never an older image with the MQTT lines below.
      # pixdcon main b365d1a (PIXD-235 an Ulanzi clock that restarted gets its page again; PIXD-209 web page
      # cleanup); rollback: sha-80e227e, keeping the current store.
      image = "ghcr.io/markus-barta/pixdcon2:sha-b365d1a@sha256:250633e1d52274ee6c68775198cd2fa2beca8cc7d670cb938002a9e72eb2aeac";
      container_name = "pixdcon";
      restart = "unless-stopped";
      read_only = true;
      cap_drop = [
        "ALL"
      ];
      security_opt = [
        "no-new-privileges:true"
      ];
      # Idle 37 MB. It refuses its large picture renders below 600 MiB free, and one render peaks at 334 MiB.
      # hsb8 has 7.7 GiB, 4.9 GiB of it available (2026-12-22).
      mem_limit = "1g";
      tmpfs = [
        "/tmp:rw,noexec,nosuid,nodev,size=32m,mode=1777"
      ];
      # The page has no login: the LAN address for the house, the tailnet address for the devices listed in
      # ../pixdcon-tailnet.nix, never a wildcard. Docker forwards exactly these addresses past the NixOS
      # firewall, which keeps 8080 closed on every other one; on tailscale0 the guard drops everybody else.
      ports = [
        "192.168.1.100:8080:8080"
        "100.64.0.3:8080:8080"
      ];
      environment = [
        "TZ=Europe/Vienna"
        "WEB_PORT=8080"
        "PIXDCON_CONFIG_PATH=/data/config.json"
        "PIXDCON2_INSTANCE=pixdcon-hsb8"
        # OPS-1159: values for its scenes from this host's broker, which has no login. CONTROL=0: pixdcon takes no
        # command over MQTT, so the page with its device list stays the only way to steer it. The three lines
        # belong together, and an image from before PIXD-228 does not know the last one.
        "MOSQUITTO_HOST=mosquitto"
        "PIXDCON2_MQTT_ANONYMOUS=1"
        "PIXDCON2_MQTT_CONTROL=0"
      ];
      volumes = [
        # The directory, not config.json: the program replaces that file. ../configuration.nix creates both.
        "/var/lib/pixdcon:/data"
        # Empty; it exists only while pixdcon-tailnet-guard.service is active. Docker must not create it, so
        # the container cannot start before the guard, not even when dockerd restarts it by itself at boot.
        {
          type = "bind";
          source = "/run/pixdcon-tailnet-guard";
          target = "/run/tailnet-guard";
          read_only = true;
          bind.create_host_path = false;
        }
      ];
    };
    # OPS-53/1057: Hetzner, own account, Pharos status only (OPS-137).
    # Keep read-only backup roots in sync with hetzner/run_backup.sh.
    restic-cron-hetzner = rec {
      build = "./restic-cron";
      container_name = "restic-cron-hetzner";
      restart = "unless-stopped";
      volumes = [
        "/etc/localtime:/etc/localtime:ro"
        "/srv/hsb8/mounts/homeassistant:/backup/srv/hsb8/mounts/homeassistant:ro"
        "/srv/hsb8/mounts/mosquitto:/backup/srv/hsb8/mounts/mosquitto:ro"
        "/etc:/backup/etc:ro"
        # Include DynamicUser state under private/ without following symlinks.
        "/var/lib:/backup/var/lib:ro"
        "/home:/backup/home:ro"
        "/root:/backup/root:ro"
        # OPS-1100: own key, account and repository
        "/run/agenix/hsb8-restic-ssh-key:/root/.ssh/id_rsa:ro"
        "./restic-cron/ssh_known_hosts:/root/.ssh/known_hosts:ro"
        "./restic-cron/hetzner/run_backup.sh:/usr/local/bin/run_backup.sh:ro"
        "./restic-cron/hetzner/run_check.sh:/usr/local/bin/run_check.sh:ro"
        "./restic-cron/hetzner/run_cleanup.sh:/usr/local/bin/run_cleanup.sh:ro"
        "./restic-cron/hetzner/start_cron.sh:/usr/local/bin/start_cron.sh:ro"
        "/var/lib/hsb8-docker/pharos-backup-status:/pharos-backup-status"
      ];
      environment = {
        RESTIC_REPOSITORY = "sftp:u387549-sub4@u387549.your-storagebox.de:/";
        CRON_BACKUP_EXPRESSION = "30 2 * * *";
        PHAROS_BACKUP_STATUS_FILE = "/pharos-backup-status/restic-cron-hetzner.json";
        # OPS-661: family servers report via the Pharos status file only (OPS-137), no mail.
        # hsb8-restic-env sets MAIL_TO; blank it here
        # (compose environment overrides env_file) so the scripts skip their ssmtp attempt
        # instead of failing on "Cannot open smtp:25" (no relay on this host by design).
        MAIL_TO = "";
      };
      env_file = [
        "/run/agenix/hsb8-restic-env"
      ];
      labels = [
        (import ../../../lib/restic-bind-label.nix ./. volumes)
        "com.centurylinklabs.watchtower.enable=false"
      ];
    };
  };
}
