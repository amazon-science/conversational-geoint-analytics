#!/bin/sh
# Point an image build at the package sources in build-sources.local.env.
#
# The python and ui Dockerfiles run this as root before their first package
# install. Each setting arrives as a build arg and is optional; an empty one
# keeps the public source the base image already uses, so with nothing set this
# changes nothing.
#
#   APT_MIRROR        replaces http://deb.debian.org in the Debian sources
#   APK_MIRROR        replaces https://dl-cdn.alpinelinux.org/alpine
#   NPM_REGISTRY      npm registry; npm rewrites package-lock URLs to it
#   PIP_INDEX_URL     uv's default index
#   PIP_TRUSTED_HOST  comma-separated host[:port]s uv reaches without
#                     verifying TLS, like pip's --trusted-host
#
# PEM/CRT files in /tmp/build-ca (COPY'd from docker/ca/) are trusted for every
# download, the mirrors included. BUILD_SOURCES_ROOT prefixes every path, so the
# tests can run this against a scratch tree.
set -eu

root=${BUILD_SOURCES_ROOT:-}
ca_dir=$root/tmp/build-ca
debian_ca_dir=$root/usr/local/share/ca-certificates
system_bundle=$root/etc/ssl/certs/ca-certificates.crt
npm_bundle=$root/usr/local/share/build-ca-bundle.crt
npmrc=$root/usr/local/etc/npmrc
uv_config=$root/etc/uv/uv.toml

# Portable `sed -i s|from|to|g`: BSD sed (macOS, where the tests also run) needs
# a different -i syntax.
replace_in() {
    sed "s|$2|$3|g" "$1" > "$1.tmp"
    mv "$1.tmp" "$1"
}

has_custom_ca() {
    for cert in "$ca_dir"/*.pem "$ca_dir"/*.crt; do
        if [ -f "$cert" ]; then return 0; fi
    done
    return 1
}

if has_custom_ca; then
    if [ -d "$debian_ca_dir" ] && command -v update-ca-certificates >/dev/null; then
        # Debian: the system store keeps these across ca-certificates upgrades.
        for cert in "$ca_dir"/*.pem "$ca_dir"/*.crt; do
            if [ -f "$cert" ]; then
                name=$(basename "$cert")
                cp "$cert" "$debian_ca_dir/build-${name%.*}.crt"
            fi
        done
        update-ca-certificates
    else
        # Alpine ships only the bundle file, so append to it. npm gets its own
        # copy because an apk upgrade can replace the system bundle.
        for cert in "$ca_dir"/*.pem "$ca_dir"/*.crt; do
            if [ -f "$cert" ]; then cat "$cert" >> "$system_bundle"; fi
        done
        cp "$system_bundle" "$npm_bundle"
        mkdir -p "$(dirname "$npmrc")"
        echo "cafile=${npm_bundle#"$root"}" >> "$npmrc"
    fi
fi

if [ -n "${APT_MIRROR:-}" ]; then
    replace_in "$root/etc/apt/sources.list.d/debian.sources" http://deb.debian.org "${APT_MIRROR%/}"
fi

if [ -n "${APK_MIRROR:-}" ]; then
    replace_in "$root/etc/apk/repositories" https://dl-cdn.alpinelinux.org/alpine "${APK_MIRROR%/}"
fi

if [ -n "${NPM_REGISTRY:-}" ]; then
    mkdir -p "$(dirname "$npmrc")"
    echo "registry=$NPM_REGISTRY" >> "$npmrc"
fi

if [ -n "${PIP_INDEX_URL:-}${PIP_TRUSTED_HOST:-}" ] || has_custom_ca; then
    mkdir -p "$(dirname "$uv_config")"
    : > "$uv_config"
    if has_custom_ca; then
        echo "system-certs = true" >> "$uv_config"
    fi
    if [ -n "${PIP_TRUSTED_HOST:-}" ]; then
        hosts=""
        for host in $(echo "$PIP_TRUSTED_HOST" | tr ',' ' '); do
            hosts="${hosts:+$hosts, }\"$host\""
        done
        echo "allow-insecure-host = [$hosts]" >> "$uv_config"
    fi
    if [ -n "${PIP_INDEX_URL:-}" ]; then
        printf '[[index]]\nurl = "%s"\ndefault = true\n' "$PIP_INDEX_URL" >> "$uv_config"
    fi
fi
