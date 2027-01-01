# HNET-1013: a car on the charging page, with what the wall box knows (energy.live.charger). No battery level, no plan and no command:
# that needs the sign-in at the car maker (OPS-80), then `ids` come here as on hsb8.
{
  services.hausnetz.car = {
    name = "Tesla";
    picture = "/var/lib/hausnetz-car/car.webp";
    model = "/var/lib/hausnetz-car/car.glb";
    modelTurn = 132;
    credits = [
      {
        text = "3D-Modell: tonielpro520, CC BY 4.0, angepasst";
        link = "https://sketchfab.com/models/59e2ead369984b1a85c800ff6cf6789d";
      }
    ];
  };

  systemd.tmpfiles.rules = [ "d /var/lib/hausnetz-car 0755 root root - -" ];
}
