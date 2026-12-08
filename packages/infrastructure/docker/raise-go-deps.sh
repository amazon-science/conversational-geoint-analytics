#!/bin/sh
# Raise a Go module's requirements to at least the given versions, then refresh
# its vendor directory if it keeps one. A requirement already at or past its
# floor is left alone, so a floor goes quiet once the tool catches up.
#
# Usage (from the module's root): raise-go-deps.sh <module>@<version>...
set -eu

for want in "$@"; do
  module=${want%@*}
  floor=${want#*@}
  have=$(GOWORK=off GOFLAGS=-mod=mod go list -m -f '{{.Version}}' "$module")
  if [ "$(printf '%s\n%s\n' "$have" "$floor" | sort -V | tail -n 1)" = "$have" ]; then
    echo "raise-go-deps: $module is already $have, at or past $floor"
  else
    GOWORK=off GOFLAGS=-mod=mod go get "$module@$floor"
  fi
done

if [ -f go.work ]; then
  go work vendor
elif [ -d vendor ]; then
  go mod vendor
fi
