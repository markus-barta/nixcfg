# OPS-855: `omw2kg` ("on my way to Kinderzimmer groß") acknowledges the call button there.
# It POSTs to a Node-RED endpoint on hsb1, which sets the room's retained call state to
# "unterwegs"; the room's display then shows a green check for one minute. The endpoint is
# LAN-only and needs no credentials. Logic and troubleshooting: PPM OPS runbook `home-leinwand-kg-taster`.
_: {
  programs.fish.functions.omw2kg = {
    description = "Acknowledge the Kinderzimmer-groß call button (on my way)";
    body = ''
      set -l r (curl -fsS -m 5 -X POST http://hsb1.lan:1880/ruf/ack 2>/dev/null)
      if test $status -ne 0
          echo "omw2kg: Node-RED auf hsb1 nicht erreichbar" >&2
          return 1
      end
      if string match -q '*"ok":true*' -- "$r"
          echo "✓ quittiert: grüner Haken für 1 Minute"
      else
          echo "Kein offener Ruf."
          return 2
      end
    '';
  };
}
