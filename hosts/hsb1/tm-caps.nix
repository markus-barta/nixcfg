# Time Machine caps — the ONE place the numbers live (OPS-226).
#
# Consumed by tm-pool.nix (documents the imperative `zfs set`, asserts the
# pairing at eval time), tm-samba.nix (`fruit:time machine max size`) and
# tm-watch.nix (the witness validates the live ZFS caps against these).
#
# Per user, all in GiB (binary), so `zfs set …G` and Samba's `…G` mean the
# same bytes:
#   refquotaG — what Time Machine may *reference*: TM's own cap. Samba must
#               advertise LESS than this (maxSizeG), so TM thins its old
#               backups while ZFS still accepts writes. TM fills whatever it
#               is given by design; referenced ≈ refquota is steady state.
#   quotaG    — hard cap INCLUDING sanoid snapshots. quota − refquota is the
#               snapshot budget; tm-watch prunes autosnap_* (oldest first, the
#               newest last) when the headroom under quota drops below 150G.
#               Limits: pruning frees only blocks no remaining snapshot holds,
#               and a write burst > 150G within one 10-minute poll still hits
#               ENOSPC — then tm-watch pages `headroom` and quota must be
#               raised by hand (there is pool slop for that).
#   maxSizeG  — Samba `fruit:time machine max size`. ≥ 32G under refquotaG
#               (asserted): Samba's free-space arithmetic is approximate
#               (max size − bands × band size) and a band is 625 MiB here.
#
# SIZING RULE (OPS-228): Time Machine's own cap must be ≥ 2× the Mac's data.
# TM never deletes the latest backup, and now and then it decides on a full
# re-copy (interrupted session, periodic verification); with 1.6T of data on
# a 2.2T cap that re-copy needs 1.6T free next to a 1.5T latest backup —
# impossible → "Backup-Volume ist voll" on 2026-09-22 15:42 despite OPS-226.
# mbp2607 holds ~1.6T on disk, less in its backup → 3250G cap. mbp2606 held
# ~0.4T when it got 1000G; since agent and build work moved there it holds more.
# Time Machine saw under 100G free on 2026-12-27 and began to delete → 1300G
# (OPS-1166), which fits the rule up to 650G per full backup. All its backups
# together took 691G on 2026-12-28; measure one after the next complete run.
# The 300G come from mbp2607's cap, so the sum of both quotas stays the same.
#
# Live commands after changing a number (both caps are imperative, never
# disko-declared — see tm-pool.nix). A raised cap goes in BEFORE the switch, a
# lowered one AFTER it (RUNBOOK, "Changing caps"); for OPS-1166 that is:
#   zfs set refquota=1364G quota=1600G tm/mailina     # raised: before
#   zfs set refquota=3300G quota=3600G tm/markus      # lowered: after
# and for OPS-1181 (only a raised quota, before):
#   zfs set refquota=3300G quota=3700G tm/markus
#
# 3700G + 1600G = 5300G of the pool's 5456G usable (used + available, 2026-12-28);
# of the other 156G, tm/agm2 may take 150G (it uses 2G), so there is no more to give away. tm/markus got its last
# 100G on 2026-12-30 (OPS-1181), because one large old snapshot ate the headroom.
{
  markus = {
    dataset = "tm/markus";
    path = "/srv/tm/markus";
    refquotaG = 3300; # ≥ 2× the Mac's ~1.6T of data
    quotaG = 3700; # 400G snapshot budget → sanoid keeps 3 dailies (tm-pool.nix)
    maxSizeG = 3250;
  };
  mailina = {
    dataset = "tm/mailina";
    path = "/srv/tm/mailina";
    refquotaG = 1364; # 1300G Samba cap + 64G margin
    quotaG = 1600; # 236G snapshot budget → 7 dailies
    maxSizeG = 1300;
  };
}
