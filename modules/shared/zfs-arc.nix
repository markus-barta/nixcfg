# OPS-1186: ZFS may use 10 % of its cache for file nodes (dnodes). With many files, containers or backup bands in use that is
# too little: the kernel thread arc_prune then throws nodes away without end, takes up to half a core, and what it threw away is
# read from the disk again. 40 % ended that at once on hsb1. The size of the cache stays as it is.
# Written at every start and switch, so it needs no restart. Way back at runtime: write 10 into the same file.
{ config, lib, ... }:
{
  config = lib.mkIf config.boot.zfs.enabled {
    systemd.tmpfiles.rules = [
      "w /sys/module/zfs/parameters/zfs_arc_dnode_limit_percent - - - - 40"
    ];
  };
}
