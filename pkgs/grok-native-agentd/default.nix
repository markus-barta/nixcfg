{
  lib,
  stdenvNoCC,
  fetchurl,
  brotli,
}:

# OPS-796: agentd accepts only the npm-grok-1.0.30 variant's exact bytes.
# Updates need a new variant in agentd first; the npm grok stays always-latest.
stdenvNoCC.mkDerivation rec {
  pname = "grok-native-agentd";
  version = "1.0.30";

  # The path is content-derived, so nixpkgs updates don't move it. A new Grok
  # version changes the hash and the path and needs a new agentd enrolment.
  outputHashMode = "recursive";
  outputHash = "sha256-c8bkKvmoxdvVzJyok1GD2BAP2WvdW+ToXe2jkHLytc4=";

  src = fetchurl {
    url = "https://registry.npmjs.org/@xai-official/grok-darwin-arm64/-/grok-darwin-arm64-${version}.tgz";
    hash = "sha512-/7FLmHU1VX+sdBGBAqDZbOqqu+3iithK9Kky3/IJBaqvxgnaeUbGFCz8f5uG6OkkoKyBZuKbwgId2iI6/e/Prw==";
  };

  nativeBuildInputs = [ brotli ];
  sourceRoot = "package";
  buildPhase = ''
    runHook preBuild
    brotli -d bin/grok.br -o bin/grok-native
    runHook postBuild
  '';

  doCheck = true;
  checkPhase = ''
    runHook preCheck
    echo "d53b6e543e482716236748914331db50145c696ac7af91f1ebdedcf5654cfecb  bin/grok-native" | sha256sum --check --strict
    runHook postCheck
  '';

  installPhase = ''
    runHook preInstall
    install -Dm0555 bin/grok-native "$out/libexec/grok-native-agentd/node_modules/@xai-official/grok/bin/grok-native"
    mkdir -p "$out/bin"
    ln -s ../libexec/grok-native-agentd/node_modules/@xai-official/grok/bin/grok-native "$out/bin/grok-native"
    runHook postInstall
  '';

  # Preserve the vendor signature and agentd's accepted binary digest.
  dontFixup = true;
  dontStrip = true;
  dontPatchShebangs = true;

  meta = {
    description = "Pinned native Grok CLI for agentd's Grok harness";
    homepage = "https://www.npmjs.com/package/@xai-official/grok-darwin-arm64";
    license = lib.licenses.asl20;
    platforms = [ "aarch64-darwin" ];
    mainProgram = "grok-native";
    sourceProvenance = [ lib.sourceTypes.binaryNativeCode ];
  };
}
