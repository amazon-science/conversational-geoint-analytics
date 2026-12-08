# Build CA certificates

Put the PEM (`.pem` or `.crt`) files for any private CA your package mirrors or
registry use in this directory. The python and ui image builds trust them for
their downloads (`../build-sources.sh` installs them), so TLS to the mirrors
verifies.

The files are git-ignored and Fangorn releases never ship any, so an update
leaves yours in place. See `docs/deployment/build-from-source.md`.
