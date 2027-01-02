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
# and for OPS-1181 (2027-01-02), after both images got their own limit (below):
#   zfs set refquota=3500G quota=3900G tm/markus      # raised: before
#   zfs set refquota=1364G quota=1400G tm/mailina     # lowered: after
#
# 3900G + 1400G = 5300G of the pool's 5456G usable (used + available, 2026-12-28);
# of the other 156G, tm/agm2 may take 150G (it uses 2G), so there is no more to give away.
#
# THE LIMIT THAT COUNTS IS INSIDE THE IMAGE (OPS-1181, 2027-01-02): imageG is
# the size of the APFS container in the Mac's sparsebundle. Samba counts band
# files; when Time Machine deletes a backup, blocks inside get free, but hardly
# any band gets empty, so Samba goes on reporting the same little room and Time
# Machine deletes the next one, and the next (2026-12-29: every backup but the
# newest). `hdiutil compact` gives almost nothing back. A container that ends
# well below Samba's cap can never fill it with bands, and the smaller number,
# the one Time Machine goes by, is then the free room inside, which rises with
# each deleted backup. Small model, same number of backups: 1 of 40 left without the limit,
# 56 of 60 with it. Set on the Mac, once, as root, with the backup mounted:
#   diskutil apfs resizeContainer <physical store> <imageG * 1073741824>B    (0 = back to the whole image)
# The store is the image's whole disk, it has no partition map; diskutil's own
# "g" would be 10^9 bytes. Tried on an encrypted image of the same make: the
# limit survives opening it again, and the way back works.
{
  markus = {
    dataset = "tm/markus";
    path = "/srv/tm/markus";
    refquotaG = 3500; # ≥ 2× the Mac's ~1.6T of data
    quotaG = 3900; # 400G snapshot budget → sanoid keeps 3 dailies (tm-pool.nix)
    maxSizeG = 3460;
    imageG = 3200; # the data reached up to 3157G on 2027-01-02, so nothing had to move
  };
  mailina = {
    dataset = "tm/mailina";
    path = "/srv/tm/mailina";
    refquotaG = 1364; # 1300G Samba cap + 64G margin
    quotaG = 1400; # with 1050G in the image that leaves 350G for 7 dailies
    maxSizeG = 1300;
    imageG = 1050; # the data reached up to 906G on 2027-01-02
  };
}
