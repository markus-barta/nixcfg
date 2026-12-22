#!/bin/bash
# Entry of the ib-gateway container: at most one start of Java, and Java types the
# password once (OPS-1127). A re-login inside the running session is not stopped here: IBC
# clicks it, supervisor.py counts it.
#
# IBC's ibcstart.sh runs Java in an endless loop. After a refused login, a timeout or
# a saved token it starts Java again, which submits the password again. Here the loop
# body runs once: whatever ends Java ends the container, and Docker does not restart it.
# Any other ibcstart.sh starts nothing: a new image, or a second start of this container.
set -euo pipefail

script="${IBC_PATH}/scripts/ibcstart.sh"
known() {
  [[ "$(sha256sum <"${script}")" == "$1 "* ]] && return
  echo "ib-gateway-once: ibcstart.sh is not the known version, nothing was started"
  exit 1
}

known cb070b4c1c0034f5feec32de5bad028d34db1cff91b82e0d431284c9c5a2bc85
sed 's/^while :$/for _ in once/' "${script}" >"${script}.once"
cat "${script}.once" >"${script}" # keeps the mode
known a18573012f1a4eefff9f794cfe503e2ac0caddb2bf75120c27730e13aa930a51

# A saved login token would replace the password login, and IB refuses those at random.
find "${TWS_SETTINGS_PATH}" -type f -name autorestart -exec rm {} +

exec "${SCRIPT_PATH}/run.sh"
