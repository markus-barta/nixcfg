# HNET-837: what the page "Strom" reads from Home Assistant here. Reading only, also for the wall box.
{
  services.hausnetz.energy.live = {
    grid = {
      power = "sensor.energymeter_leistung"; # plus = bought
      "in" = "sensor.energymeter_verbrauch";
      out = "sensor.energymeter_einspeisung";
    };
    solar = {
      power = "sensor.mppt250_leistung_pv_ertrag";
      energy = "sensor.mppt250_gesamtertrag";
    };
    battery = {
      power = "sensor.gx_device_dc_batterie_leistung";
      positive = "charge";
      level = "sensor.dyness_l_battery_id_512_ladestand";
      hold_below = "sensor.carport_gx_device_aktiver_soc_grenzwert"; # below this the system keeps the battery
      "in" = "sensor.gx_device_dc_batterie_ladeenergie";
      out = "sensor.gx_device_dc_batterie_entladeenergie";
    };
    house.power = [
      "sensor.gx_device_verbrauchsleistung_l1"
      "sensor.gx_device_verbrauchsleistung_l2"
      "sensor.gx_device_verbrauchsleistung_l3"
    ];
    charger = {
      name = "Wallbox";
      power = "sensor.tesla_wall_connector_gesamtleistung";
      connected = "binary_sensor.tesla_wall_connector_fahrzeug_verbunden";
      charging = "binary_sensor.tesla_wall_connector_schutz_geschlossen";
      session = "sensor.tesla_wall_connector_energie_des_vorgangs";
      energy = "sensor.tesla_wall_connector_energie";
    };
  };
  # HNET-994: map, film and tab icon of this house; the files lie on the host only
  services.hausnetz.placeDir = "/var/lib/hausnetz-place";
  # HNET-1000: hourly market prices from api.awattar.at (public data, the request names only a month)
  services.hausnetz.energy.marketPrices = true;
}
