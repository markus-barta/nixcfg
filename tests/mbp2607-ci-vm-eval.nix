# Offline: nix-instantiate --readonly-mode --eval --strict --json --arg root "$PWD" \
#   tests/mbp2607-ci-vm-eval.nix
{
  root,
  moduleOnly ? true,
  identityOnly ? false,
}:
let
  lib = (import <nixpkgs/lib>).extend (
    _: _: {
      hm.dag.entryBetween = before: after: data: { inherit before after data; };
    }
  );
  write = name: text: {
    inherit text;
    outPath = "/fixture/${name}";
  };
  pkgs = expectedHome: expectedHeavyPath: expectedState: {
    colima = "/fixture/colima";
    jq = "/fixture/jq";
    openssl = "/fixture/openssl";
    python3 = "/fixture/python3";
    writeText =
      name: text:
      assert lib.assertMsg (
        name != "ci-vm-host.py"
        || (
          lib.hasInfix ("STATE_DIR = " + builtins.toJSON "${expectedHome}/.local/state/ci-vm") text
          && lib.hasInfix ''/colima/_lima/colima-ci/ha.pid"'' text
          && lib.hasInfix ''DISPATCHER = "/fixture/dispatcher.sh"'' text
          && !lib.hasInfix "@stateDir@" text
          && !lib.hasInfix "@pidfile@" text
          && !lib.hasInfix "@dispatcher@" text
        )
      ) "Host helper must pin the module state, ci PID and dispatcher paths";
      assert lib.assertMsg (
        name != "ci-vm-heavy-lock.py"
        || (
          lib.hasInfix ("LOCK_PATH = " + builtins.toJSON expectedHeavyPath) text
          && lib.hasInfix "operate(action, Path(LOCK_PATH)" text
          && !lib.hasInfix "action, path, pid, now, *extra = sys.argv" text
          && !lib.hasInfix "os.environ" (lib.last (lib.splitString ''if __name__ == "__main__":'' text))
        )
      ) "Heavy helper must bake a constant absolute path and reject CLI path overrides";
      assert lib.assertMsg (
        name != "ci-host-load.py"
        || (
          lib.hasInfix (
            "HOST_LOAD_DIR = " + builtins.toJSON (toString (/. + "${expectedState}/ci-host-load"))
          ) text
          && lib.hasInfix (
            "HOST_LOAD_STATUS = " + builtins.toJSON "${expectedHome}/.local/state/ci-vm/host-load.status"
          ) text
          && !lib.hasInfix "@hostLoadDir@" text
          && !lib.hasInfix "@hostLoadStatus@" text
        )
      ) "Host-load helper must pin its per-user XDG state directory";
      (write name text)
      // lib.optionalAttrs (name == "ci-vm-heavy-lock.py") {
        outPath = "/fixture/${name}-${builtins.hashString "sha256" text}";
      };
    writeShellScriptBin = write;
  };
  fixture =
    { config, ... }:
    {
      options = {
        home.homeDirectory = lib.mkOption { type = lib.types.str; };
        xdg.configHome = lib.mkOption {
          type = lib.types.str;
          default = "/Users/markus/.config";
        };
        xdg.stateHome = lib.mkOption {
          type = lib.types.str;
          default = "${config.home.homeDirectory}/.local/state";
        };
        home.packages = lib.mkOption { type = lib.types.listOf lib.types.anything; };
        home.file = lib.mkOption { type = lib.types.attrs; };
        home.activation = lib.mkOption { type = lib.types.attrs; };
        launchd.agents = lib.mkOption { type = lib.types.attrs; };
        assertions = lib.mkOption {
          type = lib.types.listOf lib.types.attrs;
          default = [ ];
        };
        services.aeonBuilder.enable = lib.mkOption {
          type = lib.types.bool;
          default = false;
        };
        services.aeonBuilder.package = lib.mkOption {
          type = lib.types.package;
          default = {
            type = "derivation";
            outPath = "/fixture/aeon-builder";
          };
        };
      };
      config = {
        home.homeDirectory = lib.mkDefault "/Users/markus";
        services.ciVm.hostName = lib.mkDefault "mbp2607";
      };
    };
  evaluate =
    settings:
    (lib.evalModules {
      specialArgs = {
        inherit lib;
        pkgs = pkgs (settings.home.homeDirectory or "/Users/markus") (settings.services.ciVm.heavyLockPath
          or "/Users/Shared/ci-locks/${settings.services.ciVm.hostName or "mbp2607"}-heavy.lock.d"
        ) (settings.xdg.stateHome or "${settings.home.homeDirectory or "/Users/markus"}/.local/state");
      };
      modules = [
        (root + "/modules/ci-vm/default.nix")
        fixture
        settings
      ];
    }).config;
  home2607 = import (root + "/hosts/mbp2607/home.nix") {
    config = { };
    pkgs = { };
    lib = { };
    inputs = { };
  };
  home2606 = import (root + "/hosts/mbp2606/home-ci.nix") { pkgs = { }; };
  module = evaluate { services.ciVm = home2607.services.ciVm; };
  withApp =
    ids:
    evaluate {
      services.ciVm = home2607.services.ciVm // {
        githubApp = ids // {
          enable = true;
        };
      };
    };
  app = withApp {
    appId = 123;
    installationId = 456;
  };
  appCommand = (builtins.head app.home.packages).text;
  host =
    if moduleOnly then
      module
    else
      (builtins.getFlake (toString root)).homeConfigurations."markus@mbp2607".config;
  second = evaluate {
    home.homeDirectory = home2606.home.homeDirectory;
    xdg.configHome = "${home2606.home.homeDirectory}/.config";
    services.ciVm = home2606.services.ciVm;
    services.aeonBuilder.enable = true;
  };
  secondColima = builtins.fromJSON second.home.file.".config/ci-vm/colima.yaml".source.text;
  secondRepos = builtins.fromJSON second.home.file.".config/ci-vm/repositories.json".source.text;
  sized = evaluate {
    services.ciVm = {
      enable = true;
      cpus = 2;
      memoryGiB = 24;
      diskGiB = 80;
      repositories.hausnetz.repository = "inspr-at/hausnetz";
    };
  };
  sizedColima = builtins.fromJSON sized.home.file.".config/ci-vm/colima.yaml".source.text;
  undersized = evaluate {
    services.ciVm = {
      enable = true;
      memoryGiB = 15;
      repositories.hausnetz.repository = "inspr-at/hausnetz";
    };
  };
  onDemandPause = evaluate {
    services.ciVm = home2607.services.ciVm // {
      pauseUntilInputIdleSeconds = 1200;
    };
  };
  agent = host.launchd.agents.ci-vm-dispatcher;
  launch = agent.config;
  loadAgent = host.launchd.agents.ci-host-load;
  loadLaunch = loadAgent.config;
  colima = builtins.fromJSON module.home.file.".config/ci-vm/colima.yaml".source.text;
  provision = (builtins.head colima.provision).script;
  repos = builtins.fromJSON module.home.file.".config/ci-vm/repositories.json".source.text;
  two = evaluate {
    services.ciVm = {
      enable = true;
      repositories = {
        hausnetz.repository = "inspr-at/hausnetz";
        extra.repository = "inspr-at/extra";
      };
    };
  };
  customHeavy = evaluate {
    services.ciVm = {
      enable = true;
      heavyLockPath = "/fixture/custom-heavy.lock.d";
      repositories.hausnetz.repository = "inspr-at/hausnetz";
    };
  };
  helperLine =
    cfg:
    builtins.filter (line: lib.hasPrefix "export CI_VM_HEAVY_LOCK_HELPER=" line) (
      lib.splitString "\n" (builtins.head cfg.home.packages).text
    );
  # Forcing ProgramArguments forces writeText's baked-path assertion, including
  # in evaluations that previously inspected only the agent's enable flag.
  loadArguments =
    cfg:
    cfg.launchd.agents.ci-host-load.config.ProgramArguments == [
      "/fixture/python3/bin/python3"
      "-I"
      "/fixture/ci-host-load.py"
    ];
  disabled = evaluate { services.ciVm.enable = false; };
  invalid = evaluate {
    services.ciVm = {
      enable = true;
      repositories."bad/path".repository = "inspr-at/hausnetz";
    };
  };
  activation = host.home.activation.ciVmDirectories;
  command = (builtins.head module.home.packages).text;
  customXdg = evaluate {
    xdg.configHome = "/Users/markus/ci-xdg-test";
    xdg.stateHome = "/Users/markus/ci-state-test";
    services.ciVm = {
      enable = true;
      repositories.hausnetz.repository = "inspr-at/hausnetz";
    };
  };
  privateXdg =
    map
      (
        path:
        evaluate {
          xdg.stateHome = path;
          services.ciVm = {
            enable = true;
            repositories.hausnetz.repository = "inspr-at/hausnetz";
          };
        }
      )
      [
        "/Users/markus/.local/state/ci-vm"
        "/Users/markus/.local/state//ci-vm"
        "/Users/markus/.local/state/public/../ci-vm"
        "/Users/markus/.local/state/ci-vm/."
        "/Users/markus/.local/state/ci-vm/ci-host-load/.."
      ];
  normalisedXdg = evaluate {
    xdg.stateHome = "/Users/markus/public/../.local//state";
    services.ciVm = {
      enable = true;
      repositories.hausnetz.repository = "inspr-at/hausnetz";
    };
  };
  ciFiles = root + "/modules/ci-vm/files";
  moduleSource = builtins.readFile (root + "/modules/ci-vm/default.nix");
  sources = [
    moduleSource
    (builtins.readFile (root + "/hosts/mbp2607/README.md"))
  ]
  ++ map (name: builtins.readFile (ciFiles + "/${name}")) (
    builtins.attrNames (lib.filterAttrs (_: kind: kind == "regular") (builtins.readDir ciFiles))
  );
  allChecks = {
    appRuntime =
      lib.all (a: a.assertion) app.assertions
      && lib.hasInfix "export CI_VM_APP_ID=123" appCommand
      && lib.hasInfix "export CI_VM_APP_INSTALLATION_ID=456" appCommand
      && lib.hasInfix "export CI_VM_APP_KEY_FILE=/Users/markus/.inspr/secrets/agents/CI_DISPATCHER_APP_KEY.env" appCommand
      && lib.hasInfix "export CI_VM_APP_ID=${toString home2607.services.ciVm.githubApp.appId}" command
      && lib.hasInfix "export CI_VM_APP_INSTALLATION_ID=${toString home2607.services.ciVm.githubApp.installationId}" command
      && !lib.hasInfix "export CI_VM_APP_ID=" (builtins.head sized.home.packages).text;
    missingAppIdsRejected =
      lib.all
        (
          ids: lib.any (a: !a.assertion && lib.hasInfix "githubApp.appId" a.message) (withApp ids).assertions
        )
        [
          { }
          { appId = 123; }
          { installationId = 456; }
        ];
    secondRuntime =
      lib.hasInfix "export CI_VM_MODE=always-on" (builtins.head second.home.packages).text
      && lib.hasInfix "export CI_VM_AEON_BUILDER=/fixture/aeon-builder/bin/aeon-builder" (builtins.head second.home.packages)
      .text
      && !lib.hasInfix "export CI_VM_MODE=" command
      && !lib.hasInfix "export CI_VM_AEON_BUILDER=" command;
    secondHost =
      secondRepos == [
        {
          id = "hausnetz";
          repository = "inspr-at/hausnetz";
          runnerName = "mbp2606-hausnetz";
          labels = [
            "mbp2606"
            "hausnetz"
            "kvm"
            "hausnetz-browser"
          ];
        }
      ]
      && second.services.ciVm.heavyLockPath == "/Users/Shared/ci-locks/mbp2606-heavy.lock.d"
      && secondColima.cpu == 4
      && secondColima.memory == 16
      && secondColima.disk == 150
      && secondColima.rootDisk == 150
      && second.services.ciVm.mode == "always-on"
      && module.services.ciVm.mode == "on-demand"
      && (builtins.head secondColima.mounts).location == "/Users/ci/.local/state/ci-vm/secrets"
      &&
        (builtins.elemAt secondColima.mounts 1) == {
          location = "/Users/ci/.local/state/ci-host-load";
          mountPoint = "/var/lib/ci-host-load";
          writable = false;
        }
      && second.launchd.agents.ci-host-load.enable
      && loadArguments second
      && second.launchd.agents.ci-vm-dispatcher.config.EnvironmentVariables.HOME == "/Users/ci"
      && lib.all (a: a.assertion) second.assertions;
    configurableSize =
      sizedColima.cpu == 2
      && sizedColima.memory == 24
      && sizedColima.disk == 80
      && sizedColima.rootDisk == 80;
    undersizedRejected = !lib.all (a: a.assertion) undersized.assertions;
    inputPause =
      lib.hasInfix "export CI_VM_INPUT_IDLE_SECONDS=1200\n" (builtins.head second.home.packages).text
      && !lib.hasInfix "CI_VM_INPUT_IDLE_SECONDS=" command;
    inputPauseNeedsAlwaysOn = lib.any (
      a: !a.assertion && lib.hasInfix "pauseUntilInputIdleSeconds" a.message
    ) onDemandPause.assertions;
    enabled = agent.enable && host.services.ciVm.enable;
    explicitColimaHome =
      lib.hasInfix "export XDG_CONFIG_HOME=/Users/markus/.config" command
      && lib.hasInfix "export COLIMA_HOME=/Users/markus/.config/colima" command;
    explicitLimaHome = lib.hasInfix ''export LIMA_HOME="$COLIMA_HOME/_lima"'' command;
    configurableXdgHome = lib.hasInfix "export COLIMA_HOME=/Users/markus/ci-xdg-test/colima" (builtins.head customXdg.home.packages)
    .text;
    qosColimaHome = lib.hasInfix "\${colimaHome}/_lima/colima-ci/ha.pid" moduleSource;
    sharedHeavyLock =
      module.services.ciVm.heavyLockPath == "/Users/Shared/ci-locks/mbp2607-heavy.lock.d"
      && lib.hasInfix "export CI_VM_HEAVY_LOCK=/Users/Shared/ci-locks/mbp2607-heavy.lock.d" command
      && lib.hasInfix "export CI_VM_HEAVY_LOCK_HELPER=/fixture/ci-vm-heavy-lock.py" command;
    configurableHeavyLock =
      lib.hasInfix "export CI_VM_HEAVY_LOCK=/fixture/custom-heavy.lock.d" (builtins.head customHeavy.home.packages)
      .text
      && helperLine module != helperLine customHeavy;
    noLegacyColimaHome = lib.all (source: !lib.hasInfix "/.colima" source) sources;
    hardCaps = colima.cpu == 4 && colima.memory == 16 && colima.disk == 150 && colima.rootDisk == 150;
    linuxKvm = colima.arch == "aarch64" && colima.vmType == "vz" && colima.nestedVirtualization;
    singleDisk = colima.runtime == "none";
    noAutoActivation = !colima.autoActivate && !colima.sshConfig && !colima.forwardAgent;
    onlyReadOnlyMounts =
      colima.mounts == [
        {
          location = "/Users/markus/.local/state/ci-vm/secrets";
          mountPoint = "/etc/ci-vm-private/secrets";
          writable = false;
        }
        {
          location = "/Users/markus/.local/state/ci-host-load";
          mountPoint = "/var/lib/ci-host-load";
          writable = false;
        }
      ];
    hostLoadReadOnly = !(builtins.elemAt colima.mounts 1).writable;
    privateHostLoadRejected = lib.all (cfg: !lib.all (a: a.assertion) cfg.assertions) privateXdg;
    normalisedHostLoad =
      (builtins.elemAt
        (builtins.fromJSON normalisedXdg.home.file.".config/ci-vm/colima.yaml".source.text).mounts
        1
      ).location == "/Users/markus/.local/state/ci-host-load"
      && loadArguments normalisedXdg
      && lib.all (a: a.assertion) normalisedXdg.assertions;
    hostLoadXdgState =
      (builtins.elemAt
        (builtins.fromJSON customXdg.home.file.".config/ci-vm/colima.yaml".source.text).mounts
        1
      ).location == "/Users/markus/ci-state-test/ci-host-load"
      && lib.hasInfix "mkdir -p /Users/markus/ci-state-test/ci-host-load" customXdg.home.activation.ciVmDirectories.data
      && customXdg.launchd.agents.ci-host-load.enable
      && loadArguments customXdg
      && lib.hasInfix "export CI_VM_HOST_LOAD_DIR=/Users/markus/ci-state-test/ci-host-load" (builtins.head customXdg.home.packages)
      .text;
    hostLoadAgent =
      loadAgent.enable
      && loadArguments module
      && loadLaunch.StartInterval == 15
      && loadLaunch.RunAtLoad
      && ((loadLaunch.KeepAlive or null) == null || !loadLaunch.KeepAlive)
      && (loadLaunch.UserName or null) == null
      && (loadLaunch.GroupName or null) == null;
    publicHostLoadDirectory =
      lib.hasInfix "mkdir -p /Users/markus/.local/state/ci-host-load" activation.data
      && lib.hasInfix "chmod 0755 /Users/markus/.local/state/ci-host-load" activation.data;
    everyBoot =
      builtins.length colima.provision == 1 && (builtins.head colima.provision).mode == "system";
    runnerIdentity =
      (builtins.head repos) == {
        id = "hausnetz";
        repository = "inspr-at/hausnetz";
        runnerName = "mbp2607-hausnetz";
        labels = [
          "mbp2607"
          "hausnetz"
          "kvm"
          "hausnetz-browser"
        ];
      };
    extensible =
      builtins.length (builtins.fromJSON two.home.file.".config/ci-vm/repositories.json".source.text)
      == 2;
    invalidUserRejected = !lib.all (a: a.assertion) invalid.assertions;
    disabledIsInert = (disabled.launchd.agents or { }) == { } && (disabled.home.packages or [ ]) == [ ];
    positiveAssertions = lib.all (a: a.assertion) host.assertions;
    pollAndGrace =
      launch.StartInterval == 60
      && launch.RunAtLoad
      && ((launch.KeepAlive or null) == null || !launch.KeepAlive);
    standardPolicy =
      launch.ProcessType == "Standard"
      && !(launch ? LowPriorityIO)
      && !(launch ? LowPriorityBackgroundIO)
      && launch.AbandonProcessGroup;
    noBackgroundStarter = !lib.hasInfix "taskpolicy" command;
    log =
      launch.StandardOutPath == "/Users/markus/.local/share/ops-qa/state/ci-vm-dispatcher.log"
      && launch.StandardErrorPath == launch.StandardOutPath;
    activationOrdering =
      activation.before == [ "setupLaunchAgents" ] && activation.after == [ "writeBoundary" ];
    privateMountDirectory = lib.hasInfix "chmod 0700" activation.data;
    privateGuestMountParent = lib.hasInfix "install -d -o root -g root -m 0700 /etc/ci-vm-private" provision;
    noActivationStart = !lib.hasInfix "colima start" activation.data;
    nixPinned =
      lib.hasInfix "nix_version=2.31.2" provision
      && lib.hasInfix "64db528412096d718b4bf8f78f85e5ac2b714b774e5005500dee37d23f560456" provision;
    runnerPinned =
      lib.hasInfix "runner_version=2.338.2" provision
      && lib.hasInfix "670adb2f268fe21dcbb58b3db0e0aa9d5b3bddfe2c651481336e561ff86de945" provision;
    archiveHashCheck = lib.hasInfix "sha256sum --check --status" provision;
    provisioningHealthGate = lib.hasInfix "cat /proc/sys/kernel/random/boot_id >/var/lib/ci-vm/ready" provision;
    persistentUserNamespaces =
      lib.hasInfix "/etc/sysctl.d/99-ci-vm-userns.conf" provision
      && lib.hasInfix "kernel.apparmor_restrict_unprivileged_userns = 0" provision
      && lib.hasInfix "sysctl -q -p /etc/sysctl.d/99-ci-vm-userns.conf" provision;
    # Provisioning has the same check: look at the readiness helper itself.
    userNamespaceReadiness =
      lib.hasInfix ''test "$(sysctl -n kernel.apparmor_restrict_unprivileged_userns)" = 0''
        (builtins.readFile (ciFiles + "/control.sh"));
    qosBeforeRunner = lib.hasInfix "ConditionPathExists=/run/ci-vm-host-qos-ready" provision;
    nixFeatures = lib.hasInfix "system-features = nixos-test benchmark big-parallel kvm" provision;
    perRepositoryUser =
      lib.hasInfix ''user="ci-$id"'' provision && lib.hasInfix "SupplementaryGroups=kvm" provision;
    executableRunnerUnit =
      lib.hasInfix "ExecStart=$dir/bin/runsvc.sh" provision && lib.hasInfix "Type=exec" provision;
    sandboxKvm = lib.hasInfix "chmod 0666 /dev/kvm" provision;
    serviceLimits =
      lib.hasInfix "MemoryHigh=5G" provision
      && lib.hasInfix "MemoryMax=6G" provision
      && lib.hasInfix "MemoryHigh=8G" provision
      && lib.hasInfix "MemoryMax=9G" provision;
    protectedControlPath =
      lib.hasInfix "for unit in ssh.service lima-guestagent.service" provision
      && lib.hasInfix "OOMScoreAdjust=-900" provision
      && lib.hasInfix ''>"/proc/$pid/oom_score_adj"'' provision;
    guestFirewall =
      lib.hasInfix "meta skuid { $uids } ip daddr 192.168.5.2" provision
      && lib.hasInfix "Requires=ci-vm-firewall.service" provision;
    nixDiskReserve = lib.hasInfix "min-free = 5368709120" provision;
    enrollmentEnvironment = lib.all (name: lib.hasInfix "ACTIONS_RUNNER_INPUT_${name}" provision) [
      "URL"
      "TOKEN"
      "NAME"
      "LABELS"
      "UNATTENDED"
      "REPLACE"
      "DISABLEUPDATE"
    ];
    noRegistrationApi = !lib.hasInfix "registration-token" provision;
    noUnexpandedInputs =
      !lib.hasInfix "@repositories@" provision
      && !lib.hasInfix "@register@" provision
      && !lib.hasInfix "@control@" provision
      && !lib.hasInfix "@nixVersion@" provision;
  };
  # Optional identity/provisioning subset; the full gate also supports read-only
  # evaluation without Nix daemon access and remains the default.
  checks =
    if identityOnly then
      lib.filterAttrs (
        name: _:
        builtins.elem name [
          "secondHost"
          "configurableSize"
          "undersizedRejected"
          "runnerIdentity"
          "hardCaps"
          "linuxKvm"
          "singleDisk"
          "noAutoActivation"
          "onlyReadOnlyMounts"
          "hostLoadReadOnly"
          "privateHostLoadRejected"
          "normalisedHostLoad"
          "hostLoadXdgState"
          "hostLoadAgent"
          "publicHostLoadDirectory"
          "everyBoot"
          "nixPinned"
          "runnerPinned"
          "archiveHashCheck"
          "noUnexpandedInputs"
        ]
      ) allChecks
    else
      allChecks;
in
assert lib.assertMsg (lib.all (x: x) (lib.attrValues checks))
  "OPS-669 eval failed: ${
    lib.concatStringsSep ", " (lib.attrNames (lib.filterAttrs (_: v: !v) checks))
  }";
{
  inherit checks colima repos;
  activation = module.home.activation.ciVmDirectories.data;
}
