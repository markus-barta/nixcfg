# HNET-837: what the page "Strom" shows here beside the invoices, and the way to the other house. No grid meter and no battery here.
{
  services.hausnetz = {
    energy.live = {
      solar = {
        power = "sensor.kostal_piko_current_power";
        energy = "sensor.kostal_piko_total_energy";
      };
      devices = [
        {
          name = "Warmwasser-Wärmepumpe";
          icon = "heatpump";
          power = "sensor.gs8_energy_power";
          energy = "sensor.gs8_energy_total";
        }
        {
          name = "Heizkessel";
          icon = "heater";
          power = "sensor.sh1pm_hk_leistung";
          energy = "sensor.sh1pm_hk_energie";
        }
        {
          name = "Gefrierschränke";
          icon = "freezer";
          power = "sensor.gs35_energy_power";
          energy = "sensor.gs35_energy_total";
        }
        {
          name = "Gefrierschrank";
          icon = "freezer";
          power = "sensor.gs3_energy_power";
          energy = "sensor.gs3_energy_total";
        }
        {
          name = "Waschmaschine";
          icon = "washer";
          power = "sensor.gs6_energy_power";
          energy = "sensor.gs6_energy_total";
        }
        {
          name = "3D-Drucker";
          icon = "printer";
          power = "sensor.gs7_energy_power";
          energy = "sensor.gs7_energy_total";
        }
        {
          name = "Akku-Ladegerät";
          icon = "plug";
          power = "sensor.gs34_energy_power";
          energy = "sensor.gs34_energy_total";
        }
        {
          name = "Rasierapparate";
          icon = "plug";
          power = "sensor.gs5_energy_power";
          energy = "sensor.gs5_energy_total";
        }
        {
          name = "Heizungsmessung";
          icon = "heater";
          power = "sensor.gs4_energy_power";
          energy = "sensor.gs4_energy_total";
        }
        {
          name = "Arbeitsplatzlampe";
          icon = "light";
          power = "sensor.arbeitsplatzlampe_power";
          energy = "sensor.arbeitsplatzlampe_energy";
        }
      ];
    };
    # Years before the recorder: brought by hand, root-owned, readable by the service.
    energy.longFile = "/var/lib/hausnetz-energy/long.json";
    # HNET-1000: hourly market prices from api.awattar.at (public data, the request names only a month)
    energy.marketPrices = true;
    # HNET-994: map, film and tab icon of this house; the files lie on the host only
    placeDir = "/var/lib/hausnetz-place";
    homes = [
      {
        name = "JHW22";
        url = "http://100.64.0.6:8378";
      }
    ];
  };
  systemd.tmpfiles.rules = [ "d /var/lib/hausnetz-energy 0755 root root - -" ];
}
