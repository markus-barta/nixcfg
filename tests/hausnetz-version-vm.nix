# OPS-1184: the whole way of a new hausnetz on a real NixOS machine, with a made-up program and repository. Never on macOS.
# Started by hausnetz-version-vm.sh on Linux with KVM. CI does that when the command changes.
{
  pkgs ? import <nixpkgs> { system = "x86_64-linux"; },
}:
let
  inherit (pkgs) lib;
  # The made-up program: the server with readyz, and the two helpers that the units start. A real program and no
  # script, because the command looks which file runs.
  program = pkgs.writeText "main.go" ''
    package main

    import (
    	"fmt"
    	"net/http"
    	"os"
    	"path/filepath"
    	"strings"
    	"time"
    )

    const version, mode = "@VERSION@", "@MODE@"

    func add(name string) {
    	f, err := os.OpenFile("/var/lib/hausnetz/"+name, os.O_APPEND|os.O_CREATE|os.O_WRONLY, 0o600)
    	if err != nil {
    		panic(err)
    	}
    	fmt.Fprintln(f, version)
    	f.Close()
    }

    // Whether a profile already leads to this program.
    func counts() bool {
    	profiles, _ := filepath.Glob("/nix/var/nix/profiles/hausnetz-*")
    	for _, profile := range profiles {
    		if path, err := filepath.EvalSymlinks(profile); err == nil && !strings.HasSuffix(profile, "-link") && strings.HasSuffix(path, version) {
    			return true
    		}
    	}
    	return false
    }

    func main() {
    	switch {
    	case len(os.Args) > 1 && os.Args[1] == "copy-leases":
    		if _, err := os.Stat("/run/slow-" + version); err == nil {
    			time.Sleep(time.Hour)
    		}
    		os.WriteFile("/run/leases-by", []byte(version), 0o644)
    		return
    	case len(os.Args) > 1 && os.Args[1] == "shelly-heal-disconnect":
    		add("stops")
    		return
    	case mode == "dies":
    		os.Exit(1)
    	}
    	if _, err := os.Stat("/var/lib/hausnetz/poison"); err == nil {
    		os.Exit(1)
    	}
    	add("starts")
    	if mode == "poison" {
    		add("poison")
    	}
    	http.HandleFunc("/readyz", func(w http.ResponseWriter, _ *http.Request) {
    		well, says := mode == "good" || mode == "liar" || mode == "late" && !counts(), version
    		if !well {
    			w.WriteHeader(503)
    		}
    		if mode == "liar" {
    			says = "999999999999.0.0"
    		}
    		fmt.Fprintf(w, `{"ok":%t,"version":%q,"checks":{"site":%t,"ui":true}}`, well, says, well)
    	})
    	panic(http.ListenAndServe("127.0.0.1:8377", nil))
    }
  '';
  flake = pkgs.writeText "flake.nix" ''
    {
      inputs.nixpkgs.url = "github:NixOS/nixpkgs";
      outputs = { self, nixpkgs }: {
        packages.x86_64-linux.default =
          let pkgs = nixpkgs.legacyPackages.x86_64-linux;
          in import ./package.nix { inherit pkgs; source = self; };
      };
    }
  '';
  package = pkgs.writeText "package.nix" ''
    { pkgs, source }:
    pkgs.runCommandLocal "hausnetz-''${pkgs.lib.fileContents "''${source}/VERSION"}"
      {
        version = pkgs.lib.fileContents "''${source}/VERSION";
        meta.mainProgram = "hausnetz";
      }
      '''
        export HOME=$TMPDIR GOCACHE=$TMPDIR/cache GOPROXY=off GOFLAGS=-mod=mod CGO_ENABLED=0
        mkdir src && cd src && cp ''${source}/main.go ''${source}/go.mod .
        mkdir -p $out/bin
        ''${pkgs.go}/bin/go build -trimpath -o $out/bin/hausnetz .
      '''
  '';
  versions = {
    a = "261201100000.0.0";
    b = "261202100000.0.0";
    ill = "261203100000.0.0";
    dies = "261204100000.0.0";
    liar = "261205100000.0.0";
    poison = "261206100000.0.0";
    frame = "261207100000.0.0";
    word = "261208100000.0.0";
    reader = "261209100000.0.0";
    late = "261210100000.0.0";
    c = "261211100000.0.0";
    side = "261212100000.0.0";
  };
  # One history with fixed dates, so its commits are known. All on main in this order, only `side` is not.
  repository = pkgs.runCommand "hausnetz-repository" { nativeBuildInputs = [ pkgs.git ]; } ''
    export HOME=$TMPDIR GIT_AUTHOR_DATE='2026-12-01T10:00:00Z' GIT_COMMITTER_DATE='2026-12-01T10:00:00Z'
    git config --global user.name test; git config --global user.email test@example.invalid
    git init -q -b main work; cd work
    mkdir -p nix internal/hostcaps
    echo '{ }' >nix/module.nix; echo '{ }' >internal/hostcaps/capabilities.json
    cp ${flake} flake.nix; cp ${package} package.nix; printf 'module hausnetz\n\ngo 1.24\n' >go.mod
    cat >flake.lock <<'L'
    { "nodes": { "nixpkgs": { "locked": { "lastModified": 1, "narHash": "sha256-AAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAA=", "owner": "NixOS", "repo": "nixpkgs",
      "rev": "0000000000000000000000000000000000000000", "type": "github" }, "original": { "owner": "NixOS", "repo": "nixpkgs", "type": "github" } },
      "root": { "inputs": { "nixpkgs": "nixpkgs" } } }, "root": "root", "version": 7 }
    L
    release() { # VERSION MODE and the versions its data was compared with
      echo "$1" >VERSION
      sed -e "s/@VERSION@/$1/" -e "s/@MODE@/$2/" ${program} >main.go
      git add -A; git commit -q -m "release $1"
      git tag -a "v$1" -m "release $1" -m "By command: ''${3:-from v${versions.b} v${versions.a}}"
    }
    release ${versions.a} good
    release ${versions.b} good
    release ${versions.ill} ill
    release ${versions.dies} dies
    release ${versions.liar} liar
    release ${versions.poison} poison
    git checkout -q -b side; release ${versions.side} good; git checkout -q main
    echo '{ more = true; }' >nix/module.nix
    release ${versions.frame} good
    echo '{ }' >nix/module.nix
    release ${versions.word} good "no, it sends more"
    mkdir -p internal/invoicewire; echo new >internal/invoicewire/wire.go
    release ${versions.reader} good
    git rm -q -r internal/invoicewire
    release ${versions.late} late
    release ${versions.c} good
    mkdir $out
    for v in ${lib.concatStringsSep " " (lib.attrValues versions)}; do
      git rev-parse "v$v^{commit}" | tr -d '\n' >"$out/rev-$v"
      mkdir "$out/src-$v"; git archive "v$v" | tar -x -C "$out/src-$v"
    done
    # Without the hooks of the template: they would refer to the store, and then `pinned` gets other paths than the flake.
    git clone -q --bare --template= . "$out/hausnetz.git"
  '';
  pinned = version: {
    rev = builtins.readFile "${repository}/rev-${version}";
    packages.x86_64-linux.default = import package {
      inherit pkgs;
      # The same content and name as in the flake, so the same program.
      source = builtins.path {
        name = "source";
        path = "${repository}/src-${version}";
      };
    };
  };
in
pkgs.testers.runNixOSTest {
  name = "hausnetz-version";
  nodes.machine =
    {
      config,
      utils,
      ...
    }:
    let
      hausnetz = lib.getExe config.services.hausnetz.package;
    in
    {
      imports = [ ../modules/hausnetz-version ];
      # As far as the version matters: the units of hausnetz's own module that start its program.
      options.services.hausnetz = {
        package = lib.mkOption { type = lib.types.package; };
        energy.enable = lib.mkEnableOption "the invoice reader";
        # HNET-842: the fake host has both companion services below.
        discovery.leasesFile = lib.mkOption { default = "/run/fixture-leases.json"; };
        shellyHeal.interface = lib.mkOption { default = "fixture-radio"; };
        shellyHeal.mode = lib.mkOption { default = "inspect"; };
      };
      config = {
        virtualisation = {
          memorySize = 3072;
          cores = 2;
          diskSize = 4096;
          writableStoreUseTmpfs = false;
        };
        nix.settings.substituters = lib.mkForce [ ];
        # What the made-up program needs to be built without a network.
        system.extraDependencies = [
          pkgs.stdenv
          pkgs.stdenvNoCC
          pkgs.go
          pkgs.path
          repository
        ]
        # All but `b` are there already, that one is built in the machine.
        ++ map (version: (pinned version).packages.x86_64-linux.default) (
          with versions;
          [
            ill
            dies
            liar
            poison
            late
            c
          ]
        );
        services.hausnetz.energy.enable = true;
        nixcfg.hausnetzVersion = {
          enable = true;
          source = lib.mkDefault (pinned versions.a);
          nixpkgs = pkgs.path;
          repository = "file:///srv/hausnetz.git";
        };
        specialisation.newer.configuration.nixcfg.hausnetzVersion.source = pinned versions.c;
        systemd.tmpfiles.rules = [ "C /srv/hausnetz.git - - - - ${repository}/hausnetz.git" ];
        systemd.services.hausnetz-leases.serviceConfig = {
          Type = "oneshot";
          ExecStart = "${hausnetz} copy-leases";
        };
        systemd.services.hausnetz-shelly-radio = {
          partOf = [ "hausnetz.service" ];
          serviceConfig.ExecStart = "${pkgs.coreutils}/bin/sleep infinity";
        };
        systemd.services."hausnetz-invoice-reader@".serviceConfig.ExecStart = "${hausnetz} invoice-reader";
        systemd.services.hausnetz = {
          wantedBy = [ "multi-user.target" ];
          wants = [
            "hausnetz-leases.service"
            "hausnetz-shelly-radio.service"
          ];
          after = [
            "hausnetz-leases.service"
            "hausnetz-shelly-radio.service"
          ];
          stopIfChanged = false;
          startLimitIntervalSec = 0;
          serviceConfig = {
            ExecStart = utils.escapeSystemdExecArgs [
              hausnetz
              "--listen"
              "127.0.0.1:8377"
            ];
            ExecStopPost = "${hausnetz} shelly-heal-disconnect";
            DynamicUser = true;
            StateDirectory = "hausnetz";
            ProtectSystem = "strict";
            Restart = "on-failure";
            RestartSec = "2s";
          };
        };
      };
    };
  testScript =
    { nodes, ... }:
    ''
      v = {${lib.concatStringsSep ", " (lib.mapAttrsToList (n: x: ''"${n}": "${x}"'') versions)}}
      base = "${nodes.machine.system.build.toplevel}"

      def runs(name):
          machine.wait_until_succeeds("curl -fsS -m 3 http://127.0.0.1:8377/readyz | grep -F " + v[name], timeout=30)
          machine.succeed("hausnetz-version check")
          said = machine.succeed("hausnetz-version list")
          assert said.splitlines()[0].split() == ["counts", v[name]], said

      def put(name, want=0):
          code, said = machine.execute(f"hausnetz-version put v{v[name]} 2>&1")
          assert code == want, (code, said)
          return said

      def back(want=0):
          code, said = machine.execute("hausnetz-version back 2>&1")
          assert code == want, (code, said)
          return said

      def refused(name, why):
          pid = machine.succeed("systemctl show hausnetz -P MainPID")
          said = put(name, 2)
          assert "nothing changed" in said and why in said, said
          assert pid == machine.succeed("systemctl show hausnetz -P MainPID"), "it was touched"

      def keep(text):
          machine.succeed(f"echo {text} >/var/lib/private/hausnetz/keep")

      def kept(text):
          machine.succeed(f"grep -qx {text} /var/lib/private/hausnetz/keep")

      start_all()
      machine.wait_for_unit("multi-user.target")
      machine.wait_until_succeeds("test -e /srv/hausnetz.git/HEAD")

      with subtest("a new host starts the pinned one"):
          runs("a")
          assert "no way back" in back(2)
          keep("one")
          exe = machine.succeed("systemctl show 'hausnetz-invoice-reader@x' -P ExecStart")
          assert v["a"] + "/bin/hausnetz" in exe, exe

      with subtest("a new version by command"):
          said = put("b")
          assert "runs (before: " + v["a"] in said, said
          runs("b")
          kept("one")
          assert machine.succeed("cat /run/leases-by") == v["b"]
          # The old program made the old one's stop, and the data from before lies there.
          assert machine.succeed("tail -n1 /var/lib/private/hausnetz/stops").strip() == v["a"]
          machine.succeed("grep -qx one /var/lib/hausnetz-version/data/*-" + v["a"] + "/keep")
          machine.succeed("systemctl is-active hausnetz-shelly-radio")

      with subtest("not well, not even starting, another version than it should be: the one before runs again by itself"):
          keep("two")
          for bad in ("ill", "dies", "liar"):
              said = put(bad, 3)
              assert v["b"] + " runs, with the data as it is now" in said, said
              runs("b")
              kept("two")
              # Nobody knows whether `a` reads what the broken one may have written.
              assert "no way back" in back(2)

      with subtest("well at first, and not well any more when it counts: the one before counts again"):
          put("late", 3)
          runs("b")
          kept("two")
          assert "no way back" in back(2)

      with subtest("nothing starts it while its data is copied"):
          held = "/run/hausnetz-version/hausnetz-${builtins.substring 0 12 (pinned versions.a).rev}.hold"
          machine.fail(f"test -e {held}")
          machine.succeed(f"touch {held}", "systemctl stop hausnetz", "echo nobody >/run/leases-by", "systemctl start hausnetz")
          machine.fail("systemctl is-active hausnetz")
          assert machine.succeed("cat /run/leases-by").strip() == "nobody"
          machine.succeed(f"rm {held}", "systemctl start hausnetz")
          runs("b")
          assert machine.succeed("cat /run/leases-by") == v["b"]

      with subtest("what is refused, without touching the running one"):
          refused("side", "not on main")
          refused("frame", "through the server's configuration, it changes nix/module.nix")
          refused("reader", "through the server's configuration, it changes internal/invoicewire")
          refused("word", "does not say")
          refused("b", "counts already")
          refused("a", "older than")
          code, said = machine.execute("hausnetz-version put v261231100000.0.0 2>&1")
          assert code == 2 and "can't be fetched" in said, said
          for wrong in ("put", "put main", "put v1", "back now", "", "list all"):
              code, said = machine.execute("hausnetz-version " + wrong + " 2>&1")
              assert code == 2 and "usage" in said, (wrong, said)
          machine.succeed("systemd-run --unit=holder $(command -v flock) /run/hausnetz-deploy.lock $(command -v sleep) 600")
          machine.wait_until_succeeds("! flock -n /run/hausnetz-deploy.lock true")
          refused("c", "a deployment is running")
          machine.succeed("systemctl stop holder")

      with subtest("somebody stopped it: it stays stopped"):
          machine.succeed("systemctl stop hausnetz")
          assert "somebody stopped it" in put("c", 2)
          assert "somebody stopped it" in back(2)
          machine.fail("systemctl is-active hausnetz", "hausnetz-version check")
          machine.succeed("systemctl start hausnetz")
          runs("b")

      with subtest("one step back, not two, and forward again"):
          # The old one's copy of the leases is still under way: the new one makes its own.
          machine.succeed("touch /run/slow-" + v["b"], "systemctl start --no-block hausnetz-leases")
          machine.wait_until_succeeds("systemctl show -P ActiveState hausnetz-leases | grep activating")
          put("c")
          runs("c")
          assert machine.succeed("cat /run/leases-by") == v["c"]
          machine.succeed("rm /run/slow-" + v["b"])
          back()
          runs("b")
          assert "no way back" in back(2)

      with subtest("the profile leads nowhere: the pinned one runs, and it is said"):
          machine.succeed("systemctl start hausnetz-version-check")
          machine.succeed("ln -sfn /nowhere $(echo /nix/var/nix/profiles/hausnetz-????????????)", base + "/activate", "systemctl restart hausnetz")
          machine.wait_until_succeeds("curl -fsS -m 3 http://127.0.0.1:8377/readyz | grep -F " + v["a"], timeout=30)
          machine.fail("hausnetz-version check", "systemctl start hausnetz-version-check")
          assert "leads nowhere" in machine.succeed("hausnetz-version list")
          assert "leads nowhere" in put("c", 2)

      with subtest("the same from the first one"):
          machine.succeed("systemctl stop hausnetz", "rm -r /nix/var/nix/profiles/hausnetz-*", base + "/activate", "systemctl start hausnetz")
          runs("a")
          put("b")
          back()
          runs("a")
          kept("two")
          assert "no way back" in back(2)
          machine.succeed("systemctl restart hausnetz")
          runs("a")
          # Whoever asked for it is gone: it goes on by itself.
          machine.succeed("systemd-run --collect --unit=try hausnetz-version put v" + v["b"])
          machine.wait_until_succeeds("systemctl is-active hausnetz-version")
          machine.succeed("systemctl kill --signal=KILL try")
          machine.wait_until_succeeds("tail -n 1 /var/lib/hausnetz-version/log | grep -F '" + v["b"] + " runs'", timeout=120)
          runs("b")

      with subtest("a restart of the machine, and a power cut in the middle of a try"):
          machine.shutdown()
          machine.start()
          machine.wait_for_unit("multi-user.target")
          runs("b")
          machine.succeed("systemd-run --collect --unit=try hausnetz-version put v" + v["ill"])
          machine.wait_until_succeeds("curl -sS -m 3 http://127.0.0.1:8377/readyz | grep -F " + v["ill"], timeout=120)
          machine.crash()
          machine.start()
          machine.wait_for_unit("multi-user.target")
          runs("b")

      with subtest("the try is stopped from outside: what counts runs again"):
          machine.succeed("systemd-run --collect --unit=try hausnetz-version put v" + v["ill"])
          machine.wait_until_succeeds("curl -sS -m 3 http://127.0.0.1:8377/readyz | grep -F " + v["ill"], timeout=120)
          machine.succeed("systemctl stop hausnetz-version")
          runs("b")

      with subtest("the command is killed on the spot: what counts runs again"):
          machine.succeed("systemd-run --collect --unit=try hausnetz-version put v" + v["ill"])
          machine.wait_until_succeeds("curl -sS -m 3 http://127.0.0.1:8377/readyz | grep -F " + v["ill"], timeout=120)
          machine.succeed("systemctl kill --signal=KILL hausnetz-version")
          machine.wait_until_succeeds("tail -n 1 /var/lib/hausnetz-version/log | grep -F '" + v["b"] + " runs'", timeout=120)
          machine.succeed("grep -F 'the command was killed' /var/lib/hausnetz-version/log")
          runs("b")
          # The program that ran also made the stop.
          assert machine.succeed("tail -n1 /var/lib/private/hausnetz/stops").strip() == v["ill"]
          machine.fail("ls /run/hausnetz-version/*.trying")

      with subtest("somebody stops it while the new one is built: it stays stopped"):
          machine.succeed("systemd-run --collect --unit=try hausnetz-version put v" + v["c"])
          machine.wait_until_succeeds("tail -n 1 /var/lib/hausnetz-version/log | grep -F 'building " + v["c"] + "'")
          machine.succeed("systemctl stop hausnetz")
          machine.wait_until_fails("systemctl is-active hausnetz-version", timeout=120)
          machine.fail("systemctl is-active hausnetz")
          machine.succeed("tail -n 1 /var/lib/hausnetz-version/log | grep 'somebody stopped it'")
          machine.succeed("systemctl start hausnetz")
          runs("b")

      with subtest("the data is ruined and nothing starts any more: exit 4, and the runbook's way out"):
          def repair(said, number):
              copy = said.split("The data from before the try: ")[1].split()[0]
              assert copy.startswith("/var/lib/hausnetz-version/data/"), said
              machine.succeed(
                  "systemctl stop hausnetz",
                  f"mv /var/lib/private/hausnetz /var/lib/private/hausnetz.broken{number}",
                  f"cp -a {copy} /var/lib/private/hausnetz",
                  "systemctl start hausnetz",
              )
              runs("b")
              kept("three")

          keep("three")
          said = put("poison", 4)
          assert "LOOK NOW" in said, said
          repair(said, 1)
          # The same when the command itself is killed.
          machine.succeed("systemd-run --collect --unit=try hausnetz-version put v" + v["poison"])
          machine.wait_until_succeeds("test -e /var/lib/private/hausnetz/poison", timeout=120)
          machine.succeed("systemctl kill --signal=KILL hausnetz-version")
          said = machine.wait_until_succeeds("tail -n 1 /var/lib/hausnetz-version/log | grep 'LOOK NOW'", timeout=120)
          repair(said, 2)

      with subtest("a newer pin brings its program, and the way back of the host brings the one that ran with it"):
          machine.succeed(base + "/specialisation/newer/bin/switch-to-configuration test")
          runs("c")
          refused("b", "older than")
          machine.succeed(base + "/bin/switch-to-configuration test")
          runs("b")

      with subtest("a collection of garbage keeps what runs and what ran before"):
          put("c")
          machine.succeed("nix-collect-garbage >&2")
          runs("c")
          back()
          runs("b")
          put("c")
          machine.succeed("nix-collect-garbage -d >&2")
          runs("c")
          # `b` is gone with the old states of the profile, or it is still there: never a way that leads nowhere.
          if "nothing" in machine.succeed("hausnetz-version list").splitlines()[1]:
              assert "no way back" in back(2)
              runs("c")
          else:
              back()
              runs("b")

      with subtest("another pin ends the way back"):
          if v["b"] not in machine.succeed("hausnetz-version list").splitlines()[0]:
              machine.succeed("systemctl stop hausnetz", "rm -r /nix/var/nix/profiles/hausnetz-*", base + "/activate", "systemctl start hausnetz")
              put("b")
          put("c")
          assert v["b"] in machine.succeed("hausnetz-version list").splitlines()[1]
          machine.succeed(base + "/specialisation/newer/bin/switch-to-configuration test")
          machine.succeed(base + "/bin/switch-to-configuration test")
          runs("c")
          assert "no way back" in back(2)
    '';
}
