# HNET-842: reads the Home Assistant on this host and shows the car. HNET-837: it also steers the charging, with a user of
# its own ("hausnetz-car": no administrator, local only). What it may send is fixed in hausnetz: charging on, charging off,
# the charge limit, read again. Rollback: drop controlTokenFile, then it only shows. T143 checks that the two
# keys are wired apart; that the users are ordinary ones was checked when the keys were made.
{ config, secretPath, ... }:
{
  age.secrets.hsb8-hausnetz-ha-token = {
    file = secretPath "hsb8-hausnetz-ha-token.age";
    mode = "400";
  };
  age.secrets.hsb8-hausnetz-car-control-token = {
    file = secretPath "hsb8-hausnetz-car-control-token.age";
    mode = "400";
  };

  services.hausnetz = {
    homeAssistant = {
      url = "http://127.0.0.1:8123";
      tokenFile = config.age.secrets.hsb8-hausnetz-ha-token.path;
    };
    car = {
      name = "Model Y";
      # The entities here have German names.
      ids = {
        switch = "switch.my_aufladung";
        limit = "number.my_ladelimit";
        charging = "sensor.my_ladestatus";
        level = "sensor.my_batteriestand";
        cable = "binary_sensor.my_ladekabel";
        status = "binary_sensor.my_status";
        location = "device_tracker.my_standort";
      };
      price = "sensor.epex_spot_data_total_price";
      controlTokenFile = config.age.secrets.hsb8-hausnetz-car-control-token.path;
      batteryKWh = 75;
      wallKW = 11;
      picture = "/var/lib/hausnetz-car/model-y.webp";
      model = "/var/lib/hausnetz-car/model-y.glb";
      modelTurn = 132;
      credits = [
        {
          text = "3D-Modell: joyemeng, CC BY 4.0, angepasst";
          link = "https://sketchfab.com/3d-models/tesla-model-y-2025-a66f7673a09d4fcb84d37111433f05a9";
        }
      ];
    };
  };

  systemd.tmpfiles.rules = [ "d /var/lib/hausnetz-car 0755 root root - -" ];
}
