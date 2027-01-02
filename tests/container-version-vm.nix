# OPS-1184: the whole way of a new version on a real NixOS machine with its own registry behind a login. Never on macOS.
# Started by container-version-vm.sh on Linux with KVM, five to ten minutes. CI does that when the command changes.
{
  pkgs ? import <nixpkgs> { system = "x86_64-linux"; },
}:
let
  inherit (pkgs) lib;
  # What the program does in each version. "eats" ruins its data and then is never well.
  program = pkgs.writeScriptBin "program" ''
    #!/bin/sh
    trap 'exit 0' TERM
    [ "$MODE" != broken ] || exit 1
    if [ -d /data ]; then echo "$NUMBER" >>/data/started; fi
    if [ "$MODE" = eats ]; then echo ruined | tee /more/keep >/data/keep; fi
    mkdir -p /www && echo "number $NUMBER" >/www/index.html
    httpd -f -p 8080 -h /www &
    wait
  '';
  image =
    {
      name,
      number,
      mode ? "good",
      day ? number,
      labels ? { },
      health ? true,
      accepted ? true,
      architecture ? pkgs.go.GOARCH,
    }:
    let
      tar = pkgs.dockerTools.buildImage {
        inherit name architecture;
        tag = "n${toString number}";
        created = "2026-12-0${toString day}T10:00:00Z";
        copyToRoot = pkgs.buildEnv {
          name = "root";
          paths = [
            pkgs.busybox
            program
          ]
          ++ lib.optional accepted (pkgs.writeTextDir "bin/accepted" "");
          pathsToLink = [ "/bin" ];
        };
        config = {
          Env = [
            "PATH=/bin"
            "NUMBER=${toString number}"
            "MODE=${mode}"
          ];
          Labels = labels;
          Cmd = [ "/bin/program" ];
        }
        // lib.optionalAttrs health {
          Healthcheck = {
            Test = [
              "CMD-SHELL"
              "test $MODE = good && wget -q -O- http://127.0.0.1:8080/ | grep -q number"
            ];
            Interval = 1000000000;
            Timeout = 2000000000;
            Retries = 3;
          };
        };
      };
    in
    # As the registry will hold it, so that the digest is known before.
    pkgs.runCommand "image-${name}-${toString number}" { nativeBuildInputs = [ pkgs.skopeo ]; } ''
      skopeo --insecure-policy --tmpdir "$TMPDIR" copy --quiet docker-archive:${tar} dir:$out
      sha256sum "$out/manifest.json" | cut -d' ' -f1 | tr -d '\n' >"$out/digest"
    '';
  calendar = day: {
    "org.opencontainers.image.version" = "26120${toString day}100000.0.0";
    "org.opencontainers.image.revision" = "abcdef${toString day}abcdef";
  };
  show =
    number: more:
    image (
      {
        name = "show";
        inherit number;
        labels = calendar number;
      }
      // more
    );
  images = {
    show1 = show 1 { };
    show2 = show 2 { };
    show3 = show 3 { mode = "broken"; };
    show4 = show 4 { mode = "eats"; };
    show5 = show 5 { };
    show6 = show 6 { architecture = if pkgs.go.GOARCH == "amd64" then "arm64" else "amd64"; };
    show7 = show 7 { };
    show8 = show 8 { };
    # Must never start: it would ruin the data at once.
    show9 = show 9 {
      mode = "eats";
      accepted = false;
    };
    # Without a version and without a health check: only the time of the build counts.
    plain1 = image {
      name = "plain";
      number = 1;
      health = false;
    };
    plain2 = image {
      name = "plain";
      number = 2;
      health = false;
    };
    plain3 = image {
      name = "plain";
      number = 3;
      mode = "broken";
      health = false;
    };
  };
  registry = "localhost:5000";
  put = name: "${lib.removeSuffix "\n" (builtins.readFile "${images.${name}}/digest")}";
  ref = name: number: "n${toString number}@sha256:${put "${name}${toString number}"}";
in
pkgs.testers.runNixOSTest {
  name = "container-version";
  globalTimeout = 2400;
  nodes.machine =
    { pkgs, ... }:
    {
      imports = [ ../modules/shared/compose-stack ];
      virtualisation = {
        docker.enable = true;
        memorySize = 2048;
        diskSize = 6144;
      };
      # Only that this one registry speaks http. No policy file: our servers have none either.
      environment.etc."containers/registries.conf".text = ''
        [[registry]]
        location = "${registry}"
        insecure = true
      '';
      environment.etc."images".source = pkgs.linkFarm "images" images;
      environment.systemPackages = [
        pkgs.jq
        pkgs.skopeo
      ];
      services.dockerRegistry = {
        enable = true;
        extraConfig.auth.htpasswd = {
          realm = "test";
          path = "/run/registry-login/users";
        };
      };
      systemd.services.registry-login = {
        requiredBy = [ "docker-registry.service" ];
        before = [ "docker-registry.service" ];
        serviceConfig.Type = "oneshot";
        serviceConfig.RemainAfterExit = true;
        path = [ pkgs.apacheHttpd ];
        script = ''
          mkdir -p /run/registry-login
          echo test >/run/registry-login/password
          htpasswd -Bbn tester test >/run/registry-login/users
          chmod 644 /run/registry-login/users
        '';
      };
      systemd.tmpfiles.rules = [
        "d /var/lib/show 0755 root root -"
        "d /var/lib/more 0755 root root -"
      ];
      nixcfg.composeStack = {
        enable = true;
        reconcile = true;
        project = "lab";
        stackName = "lab";
        autoUpdate.enable = true;
        serviceRestartTriggers.plain = [ "test" ];
        registryLogins = [
          {
            inherit registry;
            username = "tester";
            passwordFile = "/run/registry-login/password";
          }
        ];
        versions.show = {
          "with" = [ "twin" ];
          data = [
            "/var/lib/show"
            "/var/lib/more"
          ];
          accept = ''docker run --rm --network none --entrypoint test "$1" -e /bin/accepted'';
          check = "curl -fsS -m 5 http://127.0.0.1:8080/ | grep -F number >/dev/null";
          wait = 30;
        };
        versions.plain = {
          wait = 40;
          notAt = [
            "03:00-03:30"
            "23:50-00:10"
          ];
        };
        # Like a program that changes its database at the start: a script of its own asks, copies and decides.
        versions.careful.handOver = true;
        spec.services = {
          careful = {
            image = "${registry}/plain:${ref "plain" 1}";
            container_name = "careful";
            restart = "unless-stopped";
            stop_grace_period = "2s";
          };
          show = {
            image = "${registry}/show:${ref "show" 1}";
            container_name = "show";
            restart = "unless-stopped";
            stop_grace_period = "2s";
            ports = [ "127.0.0.1:8080:8080" ];
            volumes = [
              "/var/lib/show:/data"
              "/var/lib/more:/more"
            ];
          };
          twin = {
            image = "${registry}/show:${ref "show" 1}";
            container_name = "show-twin";
            restart = "unless-stopped";
            stop_grace_period = "2s";
          };
          plain = {
            image = "${registry}/plain:${ref "plain" 1}";
            container_name = "plain";
            restart = "unless-stopped";
            stop_grace_period = "2s";
          };
        };
      };
    };
  testScript = ''
    import json

    REF = json.loads("""${
      builtins.toJSON {
        show1 = ref "show" 1;
        show2 = ref "show" 2;
        show3 = ref "show" 3;
        show4 = ref "show" 4;
        show5 = ref "show" 5;
        show6 = ref "show" 6;
        show7 = ref "show" 7;
        show8 = ref "show" 8;
        show9 = ref "show" 9;
        plain1 = ref "plain" 1;
        plain2 = ref "plain" 2;
        plain3 = ref "plain" 3;
      }
    }""")
    RECORD = "/var/lib/container-versions/lab.json"
    DATA = "/var/lib/container-versions/data"


    def run(line, want):
        code, out = machine.execute(f"container-version {line} 2>&1", timeout=600)
        print(out)
        if code != want:
            print(machine.execute("tail -60 /var/lib/container-versions/lab.log; docker ps -a")[1])
            raise Exception(f"{line}: exit {code} instead of {want}")
        return out


    def now(name):
        out = machine.succeed(f"docker ps --no-trunc --filter name=^{name}$ --format '{{{{.Image}}}}'").strip()
        return next((key for key, ref in REF.items() if out.endswith(":" + ref)), out)


    def ids():
        return machine.succeed("docker ps -q --no-trunc | sort")


    def expect(show, plain):
        assert (now("show"), now("show-twin"), now("plain")) == (show, show, plain), ids()
        machine.succeed(f"curl -fsS http://127.0.0.1:8080/ | grep -qx 'number {show[-1]}'")
        assert "NOT AS" not in run("list", 0)
        machine.succeed("systemctl start container-versions-check")


    def keep():
        both = [machine.succeed(f"cat /var/lib/{name}/keep").strip() for name in ["show", "more"]]
        assert both[0] == both[1], both
        return both[0]


    def write(text):
        machine.succeed(f"echo {text} | tee /var/lib/more/keep >/var/lib/show/keep")


    def boot():
        machine.start()
        machine.wait_for_unit("compose-lab.service")
        machine.wait_until_succeeds("container-version check", timeout=120)


    machine.wait_for_unit("docker-registry.service")
    machine.wait_for_open_port(5000)
    for name in ${builtins.toJSON (lib.attrNames images)}:
        machine.succeed(
            f"skopeo --insecure-policy copy -q --preserve-digests --dest-creds tester:test dir:/etc/images/{name}"
            f" docker://${registry}/{name[:-1]}:n{name[-1]}"
        )

    with subtest("a host without a record starts the base images"):
        machine.succeed("systemctl restart compose-lab.service")
        machine.wait_until_succeeds("container-version check", timeout=90)
        expect("show1", "plain1")
        assert json.loads(machine.succeed(f"cat {RECORD}")) == {}
        write("first")

    with subtest("a new version replaces only its own containers"):
        plain = machine.succeed("docker ps -q --filter name=^plain$")
        assert "live: show n2@" in run(f"put show {REF['show2']}", 0)
        expect("show2", "plain1")
        assert plain == machine.succeed("docker ps -q --filter name=^plain$")
        assert keep() == "first"
        entry = json.loads(machine.succeed(f"cat {RECORD}"))["show"]
        assert entry["now"]["version"] == "261202100000.0.0" and entry["before"][0]["image"].endswith(REF["show1"]), entry
        machine.fail("test -e /run/container-version/config.json")
        machine.fail("test -e /root/.docker/config.json")

    with subtest("a program with a script of its own: only the one step in the middle"):
        others = machine.succeed("docker ps --format '{{.ID}} {{.Names}}' | grep -v careful | sort")
        assert "set NAME" in run(f"put careful {REF['plain2']}", 2)
        run("back careful", 2)
        run(f"set show {REF['show5']}", 2)
        run(f"set careful {REF['plain2']} --more", 2)
        # The base image, written down: from now on the configuration can't change it.
        run(f"set careful {REF['plain1']}", 0)
        careful = json.loads(machine.succeed(f"cat {RECORD}"))["careful"]
        assert careful["now"]["image"].endswith(REF["plain1"]) and careful["before"] == [], careful
        assert "not on this host" in run(f"set careful {REF['plain2']}", 2)
        machine.succeed("docker login -u tester -p test ${registry}")
        for name in ["plain2", "plain3"]:
            machine.succeed(f"docker pull -q ${registry}/plain:{REF[name]}")
        machine.succeed("docker logout ${registry}")
        assert "started: careful n2@" in run(f"set careful {REF['plain2']}", 0)
        assert now("careful") == "plain2"
        # Its script keeps the stack still while the old one is stopped, and goes back to an older one.
        assert "nobody holds" in run(f"set careful {REF['plain1']} --lock-held", 2)
        machine.succeed("systemd-run --unit=barrier flock /run/lock/compose-lab.lock $(command -v sleep) 600")
        machine.wait_until_fails("flock -n /run/lock/compose-lab.lock true")
        machine.succeed("docker stop careful")
        run(f"set careful {REF['plain1']} --lock-held", 0)
        assert now("careful") == "plain1"
        machine.succeed("systemctl stop barrier")
        # It does not work: nobody goes back by itself, and it is said.
        # More than once: Docker starts it again and again, and it must not be caught in a good moment.
        for _ in range(4):
            assert "confirm that it is up" in run(f"set careful {REF['plain3']}", 4)
        machine.wait_until_fails("systemctl start container-versions-check", timeout=60)
        assert json.loads(machine.succeed(f"cat {RECORD}"))["careful"]["now"]["image"].endswith(REF["plain3"])
        run(f"set careful {REF['plain2']}", 0)
        machine.wait_until_succeeds("systemctl start container-versions-check", timeout=60)
        # Also when there is no container of that name at all.
        machine.succeed("docker rm -f careful")
        run(f"set careful {REF['plain1']}", 0)
        assert now("careful") == "plain1"
        run(f"set careful {REF['plain2']}", 0)
        # Written down is what every later start of the stack brings.
        machine.succeed("docker rm -f careful", "systemctl restart compose-lab.service")
        assert now("careful") == "plain2"
        assert others == machine.succeed("docker ps --format '{{.ID}} {{.Names}}' | grep -v careful | sort")

    with subtest("a switch, the weekly update and a restart of the machine keep it"):
        before = ids()
        # The unit allows three starts in five minutes; the cases above have used them up on a fast machine.
        machine.succeed("systemctl reset-failed compose-lab.service")
        machine.succeed("systemctl restart compose-lab.service")
        machine.succeed("systemctl start compose-lab-update.service")
        assert ids() == before
        machine.shutdown()
        boot()
        # Scripts that people start hold this lock too, also where an older command has left it closed to them.
        for _ in range(2):
            machine.succeed("su nobody -s /bin/sh -c 'flock -n /run/lock/compose-lab.lock true'")
            machine.succeed("chmod 600 /run/lock/compose-lab.lock && systemd-tmpfiles --create")
        expect("show2", "plain1")

    with subtest("what must not come is refused and changes nothing"):
        before = ids()
        assert "not newer" in run(f"put show {REF['show1']}", 2)
        assert "already and is well" in run(f"put show {REF['show2']}", 2)
        machine.succeed("iptables -I OUTPUT -o lo -p tcp --dport 8080 -j REJECT")
        assert "already, but" in run(f"put show {REF['show2']}", 2)
        machine.succeed("iptables -D OUTPUT -o lo -p tcp --dport 8080 -j REJECT")
        assert "another platform" in run(f"put show {REF['show6']}", 2)
        assert "is not in" in run("put show n9@sha256:" + "0" * 64, 2)
        assert "may start" in run(f"put show {REF['show9']}", 2)
        run("put show n5", 2)
        run(f"put other {REF['show5']}", 2)
        run("back plain", 2)
        run("back show --with-everything", 2)
        machine.succeed("systemctl stop docker-registry")
        run(f"put show {REF['show5']}", 2)
        machine.succeed("systemctl start docker-registry")
        machine.wait_for_open_port(5000)
        assert ids() == before
        expect("show2", "plain1")

    with subtest("a version that does not work goes back by itself, with the data from before"):
        write("second")
        for bad in ["show3", "show4"]:
            assert "runs again" in run(f"put show {REF[bad]}", 3)
            expect("show2", "plain1")
            assert keep() == "second"
        machine.succeed("grep -rqx ruined /var/lib/container-versions/data/show/failed-*/0.0/keep")

    with subtest("a change that is stopped halfway goes back too"):
        machine.succeed(f"systemd-run --collect --unit=halfway container-version put show {REF['show4']}")
        machine.wait_until_succeeds("grep -qx ruined /var/lib/show/keep", timeout=60)
        machine.succeed("systemctl stop container-version")
        expect("show2", "plain1")
        assert keep() == "second"

    with subtest("the power goes while the new version ruins the data"):
        machine.succeed(f"systemd-run --collect --unit=halfway container-version put show {REF['show4']}")
        machine.wait_until_succeeds("grep -qx ruined /var/lib/show/keep", timeout=60)
        machine.crash()
        boot()
        expect("show2", "plain1")
        assert keep() == "second"
        machine.succeed("grep -q 'cut off' /var/lib/container-versions/lab.log")

    with subtest("cut off at each step of putting the data back"):
        machine.succeed("cp -a $(ls -d /var/lib/container-versions/data/show/copy-* | tail -1) /root/copy")
        steps = [
            "true",
            "mv /var/lib/show /var/lib/show.container-version-old",
            "mv /var/lib/show /var/lib/show.container-version-old; cp -a COPY/0 /var/lib/show",
            "cp -a COPY/1 /var/lib/more.container-version-new; mv /var/lib/more /var/lib/more.container-version-old",
        ]
        for number, step in enumerate(steps):
            copy = f"/var/lib/container-versions/data/show/copy-20261201T00000{number}"
            machine.succeed(f"cp -a /root/copy {copy}")
            write("wrong")
            machine.succeed(
                f"jq --arg c {copy} '.show.trying = {{image: .show.now.image, copy: $c}}' {RECORD} >/root/r && cp /root/r {RECORD}"
            )
            machine.succeed("docker stop show show-twin")
            machine.succeed(step.replace("COPY", copy))
            run("check", 1)  # it repairs, and says once that it had to
            expect("show2", "plain1")
            assert keep() == "second"
            machine.fail("ls -d /var/lib/*.container-version-*")

    with subtest("only the start was missing, and another service comes along first"):
        machine.succeed(
            f"jq '.show.trying = {{image: .show.now.image, copy: \"\"}}' {RECORD} >/root/r && cp /root/r {RECORD}",
            "docker stop show show-twin",
            "systemctl restart compose-lab-plain.service",
        )
        machine.wait_until_succeeds("container-version check", timeout=60)
        expect("show2", "plain1")
        assert keep() == "second"
        assert int(machine.succeed("ls -d /var/lib/container-versions/data/show/failed-* | wc -l")) <= 3

    with subtest("a switch in the middle of a change waits for it"):
        machine.succeed(f"systemd-run --collect --unit=halfway container-version put show {REF['show3']}")
        machine.wait_until_succeeds("grep -q trying /var/lib/container-versions/lab.json", timeout=60)
        machine.succeed("systemctl restart compose-lab.service")
        machine.fail("systemctl is-active -q container-version")
        machine.succeed(f"systemd-run --collect --unit=halfway container-version put show {REF['show3']}")
        machine.wait_until_succeeds("grep -q trying /var/lib/container-versions/lab.json", timeout=60)
        machine.succeed("container-version compose true")
        machine.wait_until_fails("systemctl is-active -q container-version", timeout=5)
        expect("show2", "plain1")
        assert keep() == "second"

    with subtest("back, alone and with the data"):
        write("third")
        run("back show", 0)
        expect("show1", "plain1")
        assert keep() == "third"
        run("back show", 2)
        run(f"put show {REF['show5']}", 0)
        write("fourth")
        run("back show --with-data", 0)
        expect("show1", "plain1")
        assert keep() == "third"
        machine.succeed("grep -rqx fourth /var/lib/container-versions/data/show/left-*/0.0/keep")

    with subtest("three versions forward and, with the data, three back"):
        for number in [2, 5, 7]:
            write(f"before{number}")
            run(f"put show {REF[f'show{number}']}", 0)
        for number, version in [(7, "show5"), (5, "show2"), (2, "show1")]:
            write("later")
            run("back show --with-data", 0)
            expect(version, "plain1")
            assert keep() == f"before{number}"
        run("back show", 2)

    with subtest("a program without a health check, a version and data"):
        run(f"put plain {REF['plain2']}", 0)
        expect("show1", "plain2")
        run(f"put plain {REF['plain1']}", 2)
        run("back plain", 0)
        expect("show1", "plain1")

    with subtest("a difference between the record and what runs is an alarm, and blocks a change"):
        machine.succeed("docker stop plain")
        assert "NOT AS WRITTEN DOWN" in run("check", 1)
        machine.fail("systemctl start container-versions-check")
        run(f"put plain {REF['plain2']}", 2)
        machine.succeed("systemctl restart compose-lab.service")
        machine.wait_until_succeeds("container-version check", timeout=60)

    with subtest("a record that can't be used stops everything and touches no container"):
        before = ids()
        machine.succeed(f"cp -p {RECORD} /root/record")
        good = f'"now": {{"image": "${registry}/show:{REF["show1"]}"}}, "before": []'
        other = "${registry}/show:" + REF["show2"]
        journals = [
            json.dumps({"image": other, "copy": copy})
            for copy in ["/root", False, DATA + "/show/copy-typo", DATA + "/show/copy-20261229T000000/../x"]
        ] + ["false", "{}", '{"image": "x", "copy": ""}']
        bads = ["", "null", "{}{}", "[]", '{"show": {}}', '{"show": {"now": {"image": "other/show:1"}, "before": []}}']
        for bad in bads + [f'{{"show": {{{good}, "trying": {journal}}}}}' for journal in journals]:
            machine.succeed(f"printf %s '{bad}' >{RECORD}")
            machine.fail("systemctl restart compose-lab.service")
            machine.fail("container-version check")
            run(f"put show {REF['show5']}", 4)
            assert ids() == before
            machine.succeed("systemctl reset-failed")
        machine.succeed(f"mv {RECORD} /root/gone")
        run(f"put show {REF['show5']}", 4)
        machine.succeed(f"cp -p /root/record {RECORD} && systemctl restart compose-lab.service")
        assert ids() == before
        expect("show1", "plain1")

    with subtest("a full disk"):
        before = ids()
        write("full")
        machine.succeed("fallocate -l $(($(df --output=avail -B1 / | tail -1) - 400000000)) /root/fill")
        assert "too little space" in run(f"put show {REF['show8']}", 2)
        machine.succeed("rm /root/fill")
        assert ids() == before
        expect("show1", "plain1")

    with subtest("quiet times"):
        for clock, code in [("03:10", 2), ("03:40", 0), ("23:55", 2), ("00:05", 2)]:
            machine.succeed(f"date -s '2027-01-05 {clock}'")
            out = run(f"put plain {REF['plain2']}", code)
            assert code == 0 or "is not changed between" in out, out

    print(machine.succeed("cat /var/lib/container-versions/lab.log | grep -E '^20.*(live|again|nothing|LOOK)'"))
    machine.fail(f"grep 'LOOK NOW' /var/lib/container-versions/lab.log | grep -vF '{REF['plain3']}'")
  '';
}
