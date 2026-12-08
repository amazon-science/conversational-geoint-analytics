#!/usr/bin/env bash
# Helm post-renderer for helm-deploy-observability.sh's one-time collector
# handover: copies the rendered manifest from stdin to stdout without its
# OpenTelemetryCollector documents, every other document unchanged.
#
# Documents are split on Helm's `---` separator lines; one is dropped when it
# has a top-level `kind: OpenTelemetryCollector`.

set -euo pipefail

exec awk '
    function flush() {
        if (!drop) printf "%s", doc
        doc = ""
        drop = 0
    }
    /^---/ { flush() }
    /^kind:[[:space:]]*OpenTelemetryCollector[[:space:]]*$/ { drop = 1 }
    { doc = doc $0 "\n" }
    END { flush() }
'
