# HNET-837: what the page "Strom" shows here beside the invoices, and the way to the other house.
{
  services.hausnetz = {
    # Years before the recorder: brought by hand, root-owned, readable by the service.
    energy.longFile = "/var/lib/hausnetz-energy/long.json";
    homes = [
      {
        name = "JHW22";
        url = "http://100.64.0.6:8378";
      }
    ];
  };
  systemd.tmpfiles.rules = [ "d /var/lib/hausnetz-energy 0755 root root - -" ];
}
