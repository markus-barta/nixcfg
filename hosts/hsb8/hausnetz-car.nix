# HNET-842: reads the Home Assistant on this host and shows the car. Display only: the user is an ordinary one, and without
# car.controlTokenFile hausnetz has no way to send a command (T143 checks that).
{ config, secretPath, ... }:
{
  age.secrets.hsb8-hausnetz-ha-token = {
    file = secretPath "hsb8-hausnetz-ha-token.age";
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
      batteryKWh = 75;
      wallKW = 11;
      picture = "/var/lib/hausnetz-car/model-y.webp";
      model = "/var/lib/hausnetz-car/model-y.glb";
      modelTurn = 132;
      credits = [
        {
          text = "3D-Modell: BloxBloger, CC BY-NC 4.0, angepasst";
          link = "https://sketchfab.com/3d-models/2025-tesla-model-y-619601e7800d418da5922c4fa7833f74";
        }
      ];
    };
  };

  systemd.tmpfiles.rules = [ "d /var/lib/hausnetz-car 0755 root root - -" ];
}
