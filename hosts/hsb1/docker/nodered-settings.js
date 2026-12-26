// Node-RED on hsb1: the settings of /data/settings.js plus a login for the editor and the admin API (OPS-561).
// Without it everyone in the home network could read, change and trigger the flows (gate, boiler, charging).
//
// Flow endpoints (http in: sounds under /webserver, the doorbell page /ruf) need no login and stay as they are.
// From /run/agenix/hsb1-nodered-admin-env:
//   NODERED_ADMIN_HASH_B64  base64 of the bcrypt hash of the editor password (base64, because compose expands "$")
//   NODERED_API_TOKEN       for scripts on the host: curl -H "Authorization: Bearer ..." http://localhost:1880/flows
// A missing or broken value closes that way in; the flows run on.
const crypto = require("crypto");

const digest = (value) => crypto.createHash("sha256").update(value).digest();

const adminAuth = (env) => {
  const hash = Buffer.from(env.NODERED_ADMIN_HASH_B64 || "", "base64").toString(
    "utf8",
  );
  const token = env.NODERED_API_TOKEN || "";
  return {
    type: "credentials",
    sessionExpiryTime: 30 * 24 * 60 * 60, // seconds
    users: /^\$2[aby]\$\d\d\$[./A-Za-z0-9]{53}$/.test(hash)
      ? [{ username: "markus", password: hash, permissions: "*" }]
      : [],
    tokens: async (given) =>
      typeof given === "string" &&
      token.length >= 32 &&
      crypto.timingSafeEqual(digest(given), digest(token))
        ? { username: "host-script", permissions: "*" }
        : null,
  };
};

module.exports = {
  ...require(process.env.NODERED_BASE_SETTINGS || "/data/settings.js"),
  adminAuth: adminAuth(process.env),
};
