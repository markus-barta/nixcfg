# The host's own root certificates, laid out as /etc/ssl/certs for a container (OPS-430).
#
# A folder, not only the bundle: most images also hold every root as a single
# file, and Go and OpenSSL read those next to the bundle. Real files, because a
# link into the store would lead nowhere inside a container.
{
  runCommand,
  openssl,
  bundle,
}:
runCommand "container-ca-certificates" { nativeBuildInputs = [ openssl ]; } ''
  mkdir "$out"
  awk -v out="$out" '
    /^-----BEGIN CERTIFICATE-----/ { file = sprintf("%s/root-%03d.pem", out, ++n) }
    file { print > file }
    /^-----END CERTIFICATE-----/ { close(file); file = "" }
  ' ${bundle}
  openssl rehash "$out"
  cp ${bundle} "$out/ca-certificates.crt"
  ln -s ca-certificates.crt "$out/ca-bundle.crt"
''
