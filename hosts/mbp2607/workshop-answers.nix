# SPELD-610: "Our AI" of the workshop's level builder (https://sd.barta.cm). Every 20 seconds the program asks the workshop whether
# its owner wants ideas. Only then it starts one short Codex run that reads nothing and uses no tools, and brings back three
# lines. While a game runs on this Mac (~/.aeon/gaming-hold) it asks nothing and ends what runs. The program and its key belong to
# the workshop's own project; the server's side is the helpers' route in hosts/csb1/docker/compose-spec.nix.
# Off: enable = false and a switch, or for now: launchctl bootout gui/$(id -u)/org.nix-community.home.workshop-answers
{ config, ... }:
let
  home = config.home.homeDirectory;
in
{
  launchd.agents.workshop-answers = {
    enable = true;
    config = {
      ProgramArguments = [
        "/opt/homebrew/bin/node"
        "${home}/.aeon/sd-lead/server/our_ai/answer.mjs"
      ];
      EnvironmentVariables = {
        HOME = home;
        LANG = "en_US.UTF-8";
        PATH = "/opt/homebrew/bin:${config.home.profileDirectory}/bin:/usr/bin:/bin:/usr/sbin:/sbin";
        SD_ANSWERS_URL = "https://sd.barta.cm";
        SD_ANSWERS_WITH = "${home}/.aeon/sd-lead/server/level/answers_with.sh";
        SD_HELPERS_KEY_FILE = "${home}/.inspr/secrets/spelldream/workshop-helpers.key";
      };
      KeepAlive = true;
      RunAtLoad = true;
      ThrottleInterval = 60;
      Nice = 10;
      # It only ever says that an answer did not come. The questions are nobody else's business.
      StandardOutPath = "/dev/null";
      StandardErrorPath = "/dev/null";
    };
  };
}
