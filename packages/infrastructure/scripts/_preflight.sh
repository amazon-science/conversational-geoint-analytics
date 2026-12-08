#!/usr/bin/env bash
# Preflight checks for AWS deploy scripts. Sourced, not executed.
#
# Provides `preflight_check` — run all checks; return non-zero on failure.
#
# Add a new check by writing a `check_<name>` function and adding it to
# the loop in `preflight_check`. Each check function:
#   - prints "  ✓ <message>" on success (to stdout)
#   - prints "  ✗ <message>" on failure (to stderr) and returns non-zero
#   - is responsible for emitting actionable remediation when it fails

# Individual checks. Each is independent — failing one doesn't stop others.

# Tool presence — fail loud now, not 30 seconds in.
check_tools() {
    local missing=()
    for tool in aws kubectl helm jq yq envsubst npm node docker; do
        command -v "$tool" >/dev/null 2>&1 || missing+=("$tool")
    done
    if [[ ${#missing[@]} -gt 0 ]]; then
        echo "  ✗ missing required tools: ${missing[*]}" >&2
        echo "    install them and retry. Locally: 'brew install ${missing[*]}' (or your distro)." >&2
        echo "    In CI: ensure the fangorn-dev image has them (see docker/dev/Dockerfile)." >&2
        return 1
    fi
    echo "  ✓ tools: aws, kubectl, helm, jq, yq, envsubst, npm, node, docker"
}

# AWS credentials work — STS responds.
check_aws_creds() {
    local sts_account
    sts_account="$(aws sts get-caller-identity --query Account --output text 2>/dev/null || true)"
    if [[ -z "$sts_account" ]]; then
        echo "  ✗ AWS credentials not working" >&2
        echo "    Run 'aws sts get-caller-identity' to debug." >&2
        echo "    Configure with 'aws sso login' or set AWS_PROFILE / vend credentials." >&2
        return 1
    fi
    PREFLIGHT_RESOLVED_ACCOUNT="$sts_account"
    echo "  ✓ AWS credentials valid (account $sts_account)"
}

# AWS account matches expectations — catches "wrong account" disasters early.
check_aws_account_match() {
    if [[ -z "${PREFLIGHT_RESOLVED_ACCOUNT:-}" ]]; then
        return 0  # creds check failed; don't double-report
    fi
    if [[ -n "${AWS_ACCOUNT:-}" ]] && [[ "$AWS_ACCOUNT" != "$PREFLIGHT_RESOLVED_ACCOUNT" ]]; then
        echo "  ✗ AWS_ACCOUNT mismatch: declared=$AWS_ACCOUNT, current credentials=$PREFLIGHT_RESOLVED_ACCOUNT" >&2
        echo "    You're authenticated against the wrong account. Switch profile or unset AWS_ACCOUNT." >&2
        return 1
    fi
    echo "  ✓ AWS account matches credentials"
}

# CDK can run — the shared root install exposes the CDK binary.
check_cdk() {
    local cdk_dir="$INFRA_DIR/aws"
    local cdk_bin="$REPO_ROOT/node_modules/.bin/cdk"
    if [[ ! -d "$cdk_dir" ]]; then
        echo "  ✗ CDK directory missing: $cdk_dir" >&2
        return 1
    fi
    if [[ ! -x "$cdk_bin" ]]; then
        echo "  ⚠ CDK dependencies not installed (will install on demand)"
        return 0  # not fatal — bootstrap-env runs `npm ci` first
    fi
    echo "  ✓ CDK ready (root node_modules present)"
}

# Cluster overlay scaffolded (or scaffold phase will create it).
check_cluster_overlay() {
    local dir="$INFRA_DIR/clusters/$TARGET"
    if [[ -d "$dir" ]]; then
        echo "  ✓ cluster overlay exists: clusters/$TARGET"
    elif [[ "${SKIP_SCAFFOLD:-false}" == "true" ]]; then
        echo "  ✗ cluster overlay missing: clusters/$TARGET (and SKIP_SCAFFOLD=true)" >&2
        echo "    Either run 'TARGET=$TARGET make new-env' first or unset SKIP_SCAFFOLD." >&2
        return 1
    else
        echo "  ✓ cluster overlay missing — will be scaffolded by phase 1"
    fi
}

# .env file present (humans need it for S3 bucket etc.; CI doesn't).
check_dotenv() {
    if [[ -n "${GITLAB_CI:-}${CI:-}" ]]; then
        return 0  # CI doesn't use .env
    fi
    if [[ ! -f "$REPO_ROOT/.env" ]]; then
        echo "  ⚠ no .env at $REPO_ROOT/.env (humans usually need this for S3_BUCKET etc.)"
        return 0  # warn, don't fail — script may not need .env
    fi
    echo "  ✓ .env present at $REPO_ROOT/.env"
}

# Deployment config resolves. When the environment ships a deployment config, prove
# it resolves BEFORE any resource is created — catches an unsupported or
# inconsistent choice (and prints the exact fix) at preflight instead of
# mid-deploy. No-op for environments without a deployment config.
check_deployment_config() {
    local config="$INFRA_DIR/config/deployments/${CLUSTER_SPEC:-$TARGET}.yaml"
    if [[ ! -f "$config" ]]; then
        return 0  # environments with no deployment config are unaffected
    fi
    local env_name="${CLUSTER_SPEC:-$TARGET}"
    local output
    if output="$(cd "$INFRA_DIR/aws" && npx --no-install tsx \
        lib/outputs/values-generator.ts --env "$env_name" --env-contract 2>&1)"; then
        echo "  ✓ deployment config resolves: config/deployments/${env_name}.yaml"
        # Cache the resolved contract so check_target_resources can read the
        # imported network / cert identifiers without resolving twice.
        PREFLIGHT_ENV_CONTRACT="$output"
    else
        echo "  ✗ deployment config does not resolve: config/deployments/${env_name}.yaml" >&2
        # The generator's message already names the exact fix — surface it.
        echo "$output" | sed 's/^/      /' >&2
        return 1
    fi
}

# Probe the TARGET account for resources the config references but CDK trusts
# blindly. The imported-VPC path uses fromVpcAttributes (no lookup), and an
# imported cert is just an ARN string — so a nonexistent VPC or a bad cert ARN
# would otherwise only fail deep into the deploy. A read-only probe here
# (describe calls, needs no write permission) turns that into an immediate,
# named failure. No-op when nothing is imported (created VPC / no cert).
#
# The imported SUBNETS get their own checks (check_imported_subnets and
# check_load_balancer_placement) because proving they exist is the easy half:
# what actually breaks a deploy is a subnet in the wrong VPC, a workload tier
# confined to one AZ, or subnets of the wrong kind for the declared edge scheme.
_contract_value() {
    # Extract KEY='value' from the cached env-contract (single-quoted by the generator).
    sed -n "s/^$1='\(.*\)'$/\1/p" <<< "${PREFLIGHT_ENV_CONTRACT:-}"
}

# The import path trusts network.cidr without a lookup, and the database proxy and
# cache admit in-VPC pod traffic from that range, so a range the VPC does not
# hold leaves both unreachable while every resource reports healthy. Args: the
# VPC id, then its associated CIDRs as `aws --output text` prints them.
check_imported_vpc_cidr() {
    local vpc_id="$1" actual="$2"
    local declared; declared="$(_contract_value FANGORN_VPC_CIDR)"
    if [[ -z "$declared" ]]; then
        echo "  ✗ the env contract carries no FANGORN_VPC_CIDR to check $vpc_id against" >&2
        echo "    Set network.cidr in the deployment config to the VPC's own CIDR." >&2
        return 1
    fi
    if [[ " $(tr '\t\n' '  ' <<< "$actual") " == *" $declared "* ]]; then
        echo "  ✓ imported VPC holds network.cidr: $declared"
        return 0
    fi
    echo "  ✗ imported VPC $vpc_id does not hold network.cidr $declared (it has: ${actual:-none})" >&2
    echo "    Set network.cidr in the deployment config to the VPC's own CIDR." >&2
    return 1
}

check_target_resources() {
    # Only meaningful once the config resolved (contract cached) and creds work.
    [[ -z "${PREFLIGHT_ENV_CONTRACT:-}" ]] && return 0
    [[ -z "${PREFLIGHT_RESOLVED_ACCOUNT:-}" ]] && return 0

    local region="$AWS_DEFAULT_REGION"
    local failed=0

    # Imported VPC + subnets — describe them; a missing id errors non-zero.
    local vpc_id; vpc_id="$(_contract_value FANGORN_VPC_ID)"
    if [[ -n "$vpc_id" ]]; then
        local vpc_cidrs
        if vpc_cidrs="$(aws ec2 describe-vpcs --vpc-ids "$vpc_id" --region "$region" \
            --query "Vpcs[0].CidrBlockAssociationSet[?CidrBlockState.State=='associated'].CidrBlock" \
            --output text 2>/dev/null)"; then
            echo "  ✓ imported VPC exists: $vpc_id ($region)"
            check_imported_vpc_cidr "$vpc_id" "$vpc_cidrs" || failed=1
        else
            echo "  ✗ imported VPC not found in $region: $vpc_id" >&2
            echo "    Check network.vpcId in the deployment config, your region, and your credentials' account." >&2
            failed=1
        fi
    fi

    # Imported certificate ARN — describe it (also confirms it's in this region).
    local cert_arn; cert_arn="$(_contract_value FANGORN_CERTIFICATE_ARN)"
    if [[ -n "$cert_arn" ]]; then
        if aws acm describe-certificate --certificate-arn "$cert_arn" --region "$region" >/dev/null 2>&1; then
            echo "  ✓ certificate ARN resolves: $cert_arn"
        else
            echo "  ✗ certificate ARN not found in $region: $cert_arn" >&2
            echo "    Check edge.certificateArn in the deployment config (it must live in the deploy region)." >&2
            failed=1
        fi
    fi

    return $failed
}

# Edge TLS. The whole edge shape rides the env contract as one JSON document
# (FANGORN_EDGE), so it can be checked with no AWS call and no cluster: is the
# declared combination internally consistent, and what will the edge actually
# look like? Reported unconditionally, because "which port does this environment
# answer on, and who holds the key" is the question an operator most often has to
# reverse-engineer from four config fields after the fact.
# Only called once check_edge_tls has cached a valid document; empty input yields
# empty output rather than an error, so a caller order slip degrades quietly.
_edge_field() {
    jq -r --arg k "$1" '.[$k] // "" | tostring' <<< "${PREFLIGHT_EDGE:-}" 2>/dev/null
}

# One comma-joined line from a LIST field of the cached document (privateIps).
_edge_list() {
    jq -r --arg k "$1" '(.[$k] // []) | join(",")' <<< "${PREFLIGHT_EDGE:-}" 2>/dev/null
}

check_edge_tls() {
    PREFLIGHT_EDGE="$(_contract_value FANGORN_EDGE)"
    if [[ -z "$PREFLIGHT_EDGE" ]]; then
        return 0  # environments with no deployment config are unaffected
    fi
    if ! jq -e . >/dev/null 2>&1 <<< "$PREFLIGHT_EDGE"; then
        echo "  ✗ edge contract is not valid JSON: $PREFLIGHT_EDGE" >&2
        echo "    This comes from the deployment config's edge: block — re-run" >&2
        echo "    the config generator to see the resolve error." >&2
        return 1
    fi

    local termination secret cert_source arn zone host port
    termination="$(_edge_field termination)"
    secret="$(_edge_field tlsSecretName)"
    cert_source="$(_edge_field certificateSource)"
    arn="$(_edge_field certificateArn)"
    zone="$(_edge_field hostedZoneId)"
    host="$(_edge_field hostname)"
    port="$(_edge_field port)"

    # Consistency. The resolver already rejects these, so reaching one here means
    # the contract was hand-edited or published by an older deploy — say exactly
    # what to change rather than letting Helm fail mid-render.
    case "$termination" in
        none)
            if [[ -n "$arn" || -n "$secret" ]]; then
                echo "  ✗ edge declares a certificate but edge.tls is none — nothing would present it" >&2
                echo "    Set edge.tls to nlb (load balancer) or envoy (in-cluster), or remove the certificate." >&2
                return 1
            fi
            ;;
        nlb)
            if [[ -z "$arn" && -z "$zone" ]]; then
                echo "  ✗ edge.tls is nlb but there is no certificate to terminate with" >&2
                echo "    Set edge.certificateArn to one you have, or edge.hostedZoneId to have one issued." >&2
                return 1
            fi
            if [[ -n "$secret" ]]; then
                echo "  ✗ edge.tls is nlb but edge.tlsSecretName is set — the load balancer never reads it" >&2
                echo "    Remove edge.tlsSecretName, or set edge.tls: envoy." >&2
                return 1
            fi
            ;;
        envoy)
            if [[ -z "$secret" ]]; then
                echo "  ✗ edge.tls is envoy but edge.tlsSecretName is empty — Envoy has nothing to present" >&2
                echo "    Set edge.tlsSecretName to a kubernetes.io/tls secret in fangorn-gateway." >&2
                return 1
            fi
            if [[ -n "$arn" ]]; then
                echo "  ✗ edge.tls is envoy but edge.certificateArn is set — the load balancer terminates nothing" >&2
                echo "    Remove edge.certificateArn, or set edge.tls: nlb." >&2
                return 1
            fi
            ;;
        *)
            echo "  ✗ edge.tls is '$termination' — expected none, nlb, or envoy" >&2
            return 1
            ;;
    esac

    local where
    case "$termination" in
        none)  where="no TLS (plain HTTP)" ;;
        nlb)   where="TLS terminates at the load balancer" ;;
        envoy) where="TLS terminates at the Envoy proxy" ;;
    esac
    echo "  ✓ edge: ${where} on port ${port}; host ${host:-<load balancer address>}; cert ${cert_source}"
}

# The Envoy TLS secret exists and is a usable keypair. Nothing provisions this
# secret — an operator creates and rotates it — so a missing or malformed one is
# the single most painful edge failure to diagnose live: the Gateway simply never
# reaches Programmed and every request is refused, with the reason buried in the
# Envoy Gateway controller's log. Two read-only `kubectl get` calls turn that into
# a named preflight failure. No-op unless the edge terminates at Envoy.
check_edge_tls_secret() {
    [[ -z "${PREFLIGHT_EDGE:-}" ]] && return 0
    [[ "$(_edge_field termination)" != "envoy" ]] && return 0
    local secret namespace
    secret="$(_edge_field tlsSecretName)"
    namespace="${FANGORN_GATEWAY_NAMESPACE:-fangorn-gateway}"
    [[ -z "$secret" ]] && return 0  # check_edge_tls already failed on this

    local json
    if ! json="$(kubectl get secret "$secret" -n "$namespace" -o json 2>/dev/null)"; then
        # Before the cluster exists there is nothing to check, and failing would
        # block the very deploy that creates it. Warn with the exact command.
        if ! kubectl get namespace "$namespace" >/dev/null 2>&1; then
            echo "  ⚠ edge TLS secret '$secret' not checked — namespace $namespace does not exist yet" >&2
            echo "    Create it after the cluster is up, BEFORE deploying the gateway:" >&2
            echo "      kubectl create secret tls $secret --cert=tls.crt --key=tls.key -n $namespace" >&2
            return 0
        fi
        echo "  ✗ edge TLS secret '$secret' not found in namespace $namespace" >&2
        echo "    The edge terminates TLS at Envoy, which presents this secret. Create it:" >&2
        echo "      kubectl create secret tls $secret --cert=tls.crt --key=tls.key -n $namespace" >&2
        return 1
    fi

    # A secret of the wrong type, or missing either half of the keypair, renders a
    # Gateway that never programs. Check both halves are present and non-empty.
    local type missing=()
    type="$(jq -r '.type // ""' <<< "$json")"
    for key in tls.crt tls.key; do
        if [[ -z "$(jq -r --arg k "$key" '.data[$k] // ""' <<< "$json")" ]]; then
            missing+=("$key")
        fi
    done
    if [[ ${#missing[@]} -gt 0 ]]; then
        echo "  ✗ edge TLS secret '$secret' is missing: ${missing[*]}" >&2
        echo "    Envoy needs both halves of the keypair. Recreate it:" >&2
        echo "      kubectl create secret tls $secret --cert=tls.crt --key=tls.key -n $namespace" >&2
        return 1
    fi
    if [[ "$type" != "kubernetes.io/tls" ]]; then
        echo "  ✗ edge TLS secret '$secret' has type '$type', not kubernetes.io/tls" >&2
        echo "    The Gateway API only accepts kubernetes.io/tls. Delete it and recreate:" >&2
        echo "      kubectl delete secret $secret -n $namespace" >&2
        echo "      kubectl create secret tls $secret --cert=tls.crt --key=tls.key -n $namespace" >&2
        return 1
    fi
    echo "  ✓ edge TLS secret '$secret' present in $namespace (kubernetes.io/tls, cert + key)"
}

# Describe the imported subnets in one call. Prints JSON; fails if any id is unknown.
_describe_imported_subnets() {
    local region="$1" ids="$2"
    # shellcheck disable=SC2086
    aws ec2 describe-subnets --subnet-ids ${ids//,/ } --region "$region" --output json \
        --query 'Subnets[].{id:SubnetId,vpc:VpcId,az:AvailabilityZone,cidr:CidrBlock,ips:AvailableIpAddressCount}' \
        2>/dev/null
}

# Map every described subnet to "public" or "private", as JSON ({"subnet-a":"public"}).
#
# Public means the subnet's EFFECTIVE route table carries an internet-gateway
# route: the table explicitly associated with it, or the VPC's main table when it
# has no explicit association. That is the rule AWS itself applies when deciding
# whether an internet-facing load balancer may use a subnet.
_subnet_kinds() {
    local vpc_id="$1" region="$2" subnet_json="$3" routes
    routes="$(aws ec2 describe-route-tables --filters "Name=vpc-id,Values=$vpc_id" \
        --region "$region" --output json \
        --query 'RouteTables[].{explicit:Associations[?SubnetId!=null].SubnetId,main:Associations[?Main]|[0].Main,gateways:Routes[].GatewayId}' \
        2>/dev/null)" || return 1
    jq -n --argjson s "$subnet_json" --argjson t "$routes" '
      def igw: [(.gateways // [])[] | select(type == "string" and startswith("igw-"))] | length > 0;
      ([$t[] | select(.main == true) | igw] | any) as $main_public
      | [$t[] | select(igw) | (.explicit // [])[]] as $public
      | [$t[] | (.explicit // [])[]] as $bound
      | reduce $s[] as $x ({}; .[$x.id] =
          (if $public | index($x.id) then "public"
           elif $bound | index($x.id) then "private"
           elif $main_public then "public" else "private" end))'
}

# Imported subnets must exist, belong to the VPC the config names, and give the
# workload tier two availability zones — the cache and the database subnet group
# each require that, and neither says so when it fails. The import path performs
# no lookup, so none of it surfaces until CloudFormation is already running.
# Caches the description for check_load_balancer_placement. No-op for a created VPC.
check_imported_subnets() {
    [[ -z "${PREFLIGHT_ENV_CONTRACT:-}" ]] && return 0
    [[ -z "${PREFLIGHT_RESOLVED_ACCOUNT:-}" ]] && return 0
    local vpc_id; vpc_id="$(_contract_value FANGORN_VPC_ID)"
    [[ -z "$vpc_id" ]] && return 0

    local region="$AWS_DEFAULT_REGION"
    local private_ids; private_ids="$(_contract_value FANGORN_PRIVATE_SUBNET_IDS)"
    if [[ -z "$private_ids" ]]; then
        echo "  ✗ imported VPC $vpc_id has no network.privateSubnetIds" >&2
        echo "    They are where the cache, the database, and the cluster nodes are placed." >&2
        return 1
    fi

    local ids
    ids="$(tr ',' ' ' <<< "${private_ids},$(_contract_value FANGORN_PUBLIC_SUBNET_IDS)" | xargs || true)"
    if ! PREFLIGHT_SUBNET_JSON="$(_describe_imported_subnets "$region" "$ids")"; then
        echo "  ✗ one or more imported subnets not found in $region: $ids" >&2
        echo "    Check network.privateSubnetIds / publicSubnetIds in the deployment config." >&2
        return 1
    fi
    echo "  ✓ imported subnets exist ($(jq length <<< "$PREFLIGHT_SUBNET_JSON") in $region)"

    local failed=0 strays azs low
    strays="$(jq -r --arg v "$vpc_id" \
        '[.[] | select(.vpc != $v) | "\(.id)(in \(.vpc))"] | join(", ")' <<< "$PREFLIGHT_SUBNET_JSON")"
    if [[ -n "$strays" ]]; then
        echo "  ✗ imported subnets not in $vpc_id: $strays" >&2
        echo "    Every subnet must belong to network.vpcId." >&2
        failed=1
    fi

    azs="$(jq --arg ids "$private_ids" \
        '($ids | split(",")) as $w | [.[] | select(.id | IN($w[])) | .az] | unique | length' \
        <<< "$PREFLIGHT_SUBNET_JSON")"
    if (( azs < 2 )); then
        echo "  ✗ workload subnets span only $azs availability zone(s)" >&2
        echo "    The cache and database subnet groups each need ≥2 AZs. Add a" >&2
        echo "    network.privateSubnetIds entry in another zone." >&2
        failed=1
    else
        echo "  ✓ workload subnets span $azs availability zones in $vpc_id"
    fi

    low="$(jq '[.[] | select(.ips < 16)] | length' <<< "$PREFLIGHT_SUBNET_JSON")"
    if (( low > 0 )); then
        echo "  ⚠ $low imported subnet(s) have < 16 free IPs — EKS Auto Mode may not place nodes" >&2
    fi
    return $failed
}

# Report declared addresses already taken by something other than our own load
# balancer, as "<ip>(<eni-id> <what>)".
#
# Nothing RESERVES a declared address: the load balancer claims it at creation
# time. That is what makes the addresses stable across a load-balancer
# replacement — but it also means anything else in the subnet can take one while
# the load balancer is absent, and then the recreate fails and the allowlist
# handed to another team is stale. An address already held by our own load
# balancer is the expected steady state, not a conflict.
#
# Args: region, comma-joined subnet ids, comma-joined addresses.
_declared_address_conflicts() {
    local region="$1" subnet_ids="$2" addresses="$3" enis
    enis="$(aws ec2 describe-network-interfaces \
        --filters "Name=subnet-id,Values=${subnet_ids}" --region "$region" --output json \
        --query 'NetworkInterfaces[].{id:NetworkInterfaceId,type:InterfaceType,description:Description,ips:PrivateIpAddresses[].PrivateIpAddress}' \
        2>/dev/null)" || return 1
    jq -rn --argjson enis "$enis" --arg ips "$addresses" '
      def ours: (.description // "") | startswith("ELB net/k8s-fangorn");
      ($ips | split(",") | map(select(length > 0))) as $addresses
      | [$addresses[] | . as $a
         | ($enis[] | select(ours | not) | select((.ips // []) | index($a))
            | "\($a)(\(.id) \(if (.description // "") == "" then .type else .description end))")]
      | join(", ")'
}

# The edge subnets must be the right KIND for the declared load-balancer scheme,
# any pinned addresses must actually sit in them, and those addresses must still
# be claimable — otherwise the load balancer is created but never becomes ready,
# long after the deploy reports success. Also prints what the deploy will create.
# The scheme and the addresses come from the edge document (check_edge_tls cached
# it); the subnets from check_imported_subnets, so this runs after both.
check_load_balancer_placement() {
    if [[ -z "${PREFLIGHT_SUBNET_JSON:-}" ]]; then
        if [[ -n "$(_edge_list privateIps)" ]]; then
            echo "  ⚠ edge.privateIps not verified — subnets don't exist until deploy (network.mode: create)" >&2
        fi
        return 0
    fi

    local region="$AWS_DEFAULT_REGION"
    local vpc_id scheme pinned edge_subnets want failed=0
    vpc_id="$(_contract_value FANGORN_VPC_ID)"
    scheme="$(_edge_field scheme)"; scheme="${scheme:-internet-facing}"
    pinned="$(_edge_list privateIps)"
    if [[ "$scheme" == "internet-facing" ]]; then
        edge_subnets="$(_contract_value FANGORN_PUBLIC_SUBNET_IDS)"; want="public"
    else
        edge_subnets="$(_contract_value FANGORN_PRIVATE_SUBNET_IDS)"; want="private"
    fi

    if [[ -z "$edge_subnets" ]]; then
        echo "  ✗ edge.scheme: $scheme has no $want subnets to use" >&2
        echo "    internet-facing needs network.publicSubnetIds; internal uses the private ones." >&2
        return 1
    fi

    local kinds wrong
    if ! kinds="$(_subnet_kinds "$vpc_id" "$region" "$PREFLIGHT_SUBNET_JSON")"; then
        echo "  ⚠ could not read route tables for $vpc_id — subnet kind unverified" >&2
    else
        wrong="$(jq -rn --argjson kinds "$kinds" --arg ids "$edge_subnets" --arg want "$want" \
            '$ids | split(",") | map(select(length > 0) | select($kinds[.] != $want)
             | "\(.)(\($kinds[.] // "unknown"))") | join(", ")')"
        if [[ -n "$wrong" ]]; then
            echo "  ✗ a $scheme load balancer needs $want subnets; these are not: $wrong" >&2
            echo "    A public subnet is one whose route table has an internet-gateway route." >&2
            failed=1
        else
            echo "  ✓ edge subnets are $want, as edge.scheme: $scheme requires"
        fi
    fi

    if [[ -n "$pinned" ]]; then
        local bad
        bad="$(jq -rn --argjson subnets "$PREFLIGHT_SUBNET_JSON" --arg ips "$pinned" --arg ids "$edge_subnets" '
          def ip2int: split(".") | map(tonumber)
            | .[0] * 16777216 + .[1] * 65536 + .[2] * 256 + .[3];
          def in_range($ip; $cidr):
            ($cidr | split("/")) as $p
            | ($p[0] | ip2int) as $base
            | (pow(2; 32 - ($p[1] | tonumber)) | floor) as $size
            | ($ip | ip2int) as $n
            | $n >= $base and $n < $base + $size;
          ($ips | split(",") | map(select(length > 0))) as $addresses
          | ($ids | split(",") | map(select(length > 0))) as $subnet_ids
          | [$addresses[] | . as $a
             | select([$subnets[] | in_range($a; .cidr)] | any | not)] as $outside
          | if ($addresses | length) != ($subnet_ids | length)
            then "\($addresses | length) address(es) for \($subnet_ids | length) edge subnet(s)"
            elif ($outside | length) > 0
            then "outside every imported subnet: \($outside | join(", "))"
            else "" end')"
        if [[ -n "$bad" ]]; then
            echo "  ✗ edge.privateIps is unusable — $bad" >&2
            echo "    Supply one address per edge subnet, each inside that subnet's CIDR, in order." >&2
            failed=1
        else
            echo "  ✓ pinned load balancer addresses sit inside the edge subnets: $pinned"
        fi

        # The addresses are only stable if the load balancer can still claim
        # them. Nothing reserves them, so prove no other interface has one.
        local conflicts
        if ! conflicts="$(_declared_address_conflicts "$region" "$edge_subnets" "$pinned")"; then
            echo "  ⚠ could not list network interfaces in $vpc_id — address availability unverified" >&2
        elif [[ -n "$conflicts" ]]; then
            echo "  ✗ declared load balancer address(es) already taken: $conflicts" >&2
            echo "    Recreating the load balancer would fail, and the addresses you handed to" >&2
            echo "    another team would be stale. Free them, or move the edge to a subnet" >&2
            echo "    dedicated to the load balancer (not shared with pod/node interfaces)." >&2
            failed=1
        else
            echo "  ✓ declared addresses are free or already held by our own load balancer"
        fi
    fi

    local edge_count; edge_count="$(tr ',' '\n' <<< "$edge_subnets" | grep -c . || true)"
    if [[ "$scheme" == "internet-facing" ]]; then
        echo "  → will create $edge_count Elastic IP(s) for an internet-facing load balancer"
    elif [[ -n "$pinned" ]]; then
        echo "  → will create an internal load balancer pinned to $pinned (no Elastic IPs)"
    else
        echo "  → will create an internal load balancer with addresses it chooses (no Elastic IPs)"
    fi
    return $failed
}

# Bedrock model reachability. The agent's #1 runtime failure is a model the
# account can't reach in this region (AccessDeniedException on InvokeModel, or a
# model not enabled). list-foundation-models is a read-only call, so probe the
# configured model here. A cross-region inference profile id (us./eu. prefix)
# maps to a base foundation-model id for the lookup.
check_bedrock_model() {
    [[ -z "${PREFLIGHT_ENV_CONTRACT:-}" ]] && return 0
    [[ -z "${PREFLIGHT_RESOLVED_ACCOUNT:-}" ]] && return 0
    local model; model="$(_contract_value FANGORN_MODEL_ID)"
    [[ -z "$model" ]] && return 0
    local region="$AWS_DEFAULT_REGION"
    # Strip a leading inference-profile region prefix (us./eu./apac.) to the
    # underlying foundation-model id that list-foundation-models returns.
    local base="${model#us.}"; base="${base#eu.}"; base="${base#apac.}"
    if aws bedrock list-foundation-models --region "$region" \
        --query "modelSummaries[?modelId=='${base}'].modelId" --output text 2>/dev/null \
        | grep -q "$base"; then
        echo "  ✓ Bedrock model available in $region: $model"
    else
        # Warn, not fail: list-foundation-models shows the catalogue, and access
        # can also be governed by an inference profile / enablement that this
        # call doesn't fully capture — so a miss is a strong signal, not a
        # certainty. Flag loudly with the exact remediation.
        echo "  ⚠ Bedrock model not listed in $region: $model" >&2
        echo "    Enable model access in the Bedrock console for $region, or set a" >&2
        echo "    reachable ai.modelId in the deployment config. (Cross-region profiles need" >&2
        echo "    the base model enabled in the profile's regions.)" >&2
    fi
}

# CDK bootstrap presence. Unless deploying with cli-credentials, `cdk deploy`
# needs the CDKToolkit stack in this account+region; a brand-new account almost
# never has it, and the failure ("need to perform SSM Parameter lookup / this
# stack uses assets") is opaque. A read-only describe here names it up front.
check_cdk_bootstrap() {
    [[ -z "${PREFLIGHT_RESOLVED_ACCOUNT:-}" ]] && return 0
    # Gate on the SYNTHESIZER, not the profile. cli-credentials synthesis deploys
    # with the caller's own credentials and never assumes the bootstrap roles, so
    # bootstrap isn't required. The profile only supplies the default synthesizer
    # and is independently overridable — a self-contained env forced back to
    # synthesizer:default DOES need bootstrap (and must be warned), while a
    # managed-aws env set to cli-credentials does NOT.
    if [[ "$(_contract_value FANGORN_SYNTHESIZER)" == "cli-credentials" ]]; then
        return 0
    fi
    local region="$AWS_DEFAULT_REGION"
    local status
    status="$(aws cloudformation describe-stacks --stack-name CDKToolkit \
        --region "$region" --query "Stacks[0].StackStatus" --output text 2>/dev/null || true)"
    if [[ "$status" == *COMPLETE* ]]; then
        echo "  ✓ CDK bootstrap present in $region (CDKToolkit: $status)"
    else
        echo "  ⚠ CDK not bootstrapped in $region (no healthy CDKToolkit stack)" >&2
        echo "    Run: (cd packages/infrastructure/aws && npx cdk bootstrap aws://${PREFLIGHT_RESOLVED_ACCOUNT}/${region})" >&2
        echo "    (Not needed with deployment.synthesizer: cli-credentials.)" >&2
    fi
}

# An interpreter that can import yaml, for the Helm render bridge. The repo venv
# first (it is what `uv sync` populates), then whatever python is on PATH.
# PREFLIGHT_PYTHON overrides. Prints the interpreter; returns non-zero if none works.
_preflight_python() {
    local candidate
    for candidate in "${PREFLIGHT_PYTHON:-}" "$REPO_ROOT/.venv/bin/python" python3 python; do
        [[ -n "$candidate" ]] || continue
        if "$candidate" -c "import yaml" >/dev/null 2>&1; then
            echo "$candidate"
            return 0
        fi
    done
    return 1
}

# Static Helm render invariants. Every check above probes AWS; this one probes
# the CHARTS — the other half of a deploy, and the half whose failures look
# healthy: a route to a Service nothing creates, an image outside the private
# registry, a Secret no manifest or operator will create, an edge ACL that admits
# nobody. The assertions are the same ones the CI render suite asserts —
# helm/render_invariants.py is the single definition, called from both — so a
# property that gates a merge also gates a live deploy.
#
# `helm template` only: no cluster, no network, no --validate. That is what makes
# it usable in a disconnected environment.
check_helm_render() {
    local module="$INFRA_DIR/helm/render_invariants.py"
    local spec="${CLUSTER_SPEC:-$TARGET}"

    if [[ ! -f "$module" ]]; then
        echo "  ⚠ Helm render invariants skipped — $module not found" >&2
        return 0
    fi
    # A cold bootstrap runs preflight BEFORE phase 1 scaffolds the overlay, so
    # there is nothing to render yet. check_cluster_overlay already reports that.
    if [[ ! -d "$INFRA_DIR/clusters/$spec" ]]; then
        echo "  ⚠ Helm render invariants skipped — clusters/$spec is not scaffolded yet"
        return 0
    fi

    local python
    if ! python="$(_preflight_python)"; then
        echo "  ⚠ Helm render invariants skipped — no Python with PyYAML available" >&2
        echo "    Run 'uv sync --all-packages --all-groups', or set PREFLIGHT_PYTHON=<interpreter>." >&2
        return 0
    fi
    # The render must know the database topology: under IAM auth the deploy
    # applies no credential ExternalSecret and the chart mounts none, under
    # password auth it applies (and the chart consumes) them. The deploy reads
    # DB_IAM_AUTH from SSM; offline, the resolved deployment config is the
    # source. Leave an explicit DB_IAM_AUTH from the caller alone.
    local iam_auth
    iam_auth="$(_contract_value FANGORN_DB_IAM_AUTH)"
    if [[ -z "${DB_IAM_AUTH:-}" && -n "$iam_auth" ]]; then
        DB_IAM_AUTH="$iam_auth" "$python" "$module" --env "$spec"
    else
        "$python" "$module" --env "$spec"
    fi
}

preflight_check() {
    echo "Running preflight checks..."
    local failed=0
    check_tools             || failed=1
    check_aws_creds         || failed=1
    check_aws_account_match || failed=1
    check_cdk               || failed=1
    check_cluster_overlay   || failed=1
    check_deployment_config || failed=1
    # Probe the imported VPC/cert, then the edge, then the subnets it lands in.
    # Each runs after check_deployment_config (they need the cached contract) and
    # check_aws_creds (they need working creds), and no-ops cleanly if those did
    # not populate. Order carries two dependencies: check_edge_tls caches the edge
    # document that check_edge_tls_secret and the placement check read, and
    # check_imported_subnets caches the subnet description the placement check
    # measures the declared addresses against.
    check_target_resources          || failed=1
    check_edge_tls                  || failed=1
    check_edge_tls_secret           || failed=1
    check_imported_subnets          || failed=1
    check_load_balancer_placement   || failed=1
    # Advisory probes (warn, never block): a missed Bedrock model or absent CDK
    # bootstrap is a strong signal but not a certainty, so they surface the fix
    # without failing preflight.
    check_bedrock_model
    check_cdk_bootstrap
    check_helm_render       || failed=1
    check_dotenv            || failed=1
    if [[ "$failed" -ne 0 ]]; then
        echo "✗ preflight failed — fix the issues above and retry" >&2
        return 1
    fi
    echo "✓ preflight passed"
}
