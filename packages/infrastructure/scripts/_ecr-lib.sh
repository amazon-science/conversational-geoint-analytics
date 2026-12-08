#!/usr/bin/env bash
# AWS partition and ECR registry DNS suffix, derived from the region, and the
# repository layout every Fangorn registry uses.
#
# The single source of the region -> partition -> ECR-domain table, and of the
# repository names. Sourced by _deploy-common.sh (every deploy script), by
# install-operators.sh and by the scripts that run outside _deploy-common.sh
# (dev-push.sh, mirror-*.sh). install.sh ships alone inside a bundle, so it
# carries a copy of every function, kept identical by
# tests/test_standalone_ecr_scripts.py.
#
# Provides:
#   resolve_aws_partition <region>  — echoes $AWS_PARTITION if set, else the
#                                     partition the region belongs to
#   resolve_ecr_domain <region>     — echoes $ECR_DOMAIN if set, else the suffix
#                                     for the partition
#   fangorn_image_prefix <registry> <env>
#                                   — <registry>/fangorn-<env>, under which an
#                                     environment's operator and other third-party
#                                     images live at their upstream paths (the
#                                     charts' global.imageRegistry)
#   fangorn_third_party_repo <env> <upstream path>
#                                   — the repository name of one of those images
#   fangorn_first_party_image <registry> <env> <image>
#                                   — a first-party image: python, ui, predictor…
#   fangorn_chart_repo <env>        — the repository name of the Helm charts
#   fangorn_chart_repository <registry> <env>
#                                   — the oci:// reference of that repository
#   fangorn_chart_repository_for_prefix <image prefix>
#                                   — the same, from fangorn_image_prefix's
#                                     output (a chart's global.imageRegistry)
#   unmirrored_images <env> <region>
#                                   — the images a deploy pulls that the
#                                     environment's ECR lacks (aws calls; needs
#                                     _manifest-lib.sh and _features-lib.sh)
#
# Every deploy script names images and charts through these. The CI image builds
# (kaniko) and the CDK ECR stack, which are not bash, build the same names on
# their own.

resolve_aws_partition() {
    local region="$1"

    if [[ -n "${AWS_PARTITION:-}" ]]; then
        echo "$AWS_PARTITION"
        return
    fi

    case "$region" in
        us-gov-*)  echo "aws-us-gov" ;;
        us-isob-*) echo "aws-iso-b" ;;
        us-iso-*)  echo "aws-iso" ;;
        *)         echo "aws" ;;
    esac
}

resolve_ecr_domain() {
    local region="$1"

    if [[ -n "${ECR_DOMAIN:-}" ]]; then
        echo "$ECR_DOMAIN"
        return
    fi

    # aws and aws-us-gov share amazonaws.com; the ISO partitions differ.
    case "$(resolve_aws_partition "$region")" in
        aws-iso)   echo "c2s.ic.gov" ;;
        aws-iso-b) echo "sc2s.sgov.gov" ;;
        *)         echo "amazonaws.com" ;;
    esac
}

fangorn_image_prefix() {
    echo "$1/fangorn-$2"
}

fangorn_third_party_repo() {
    echo "fangorn-$1/$2"
}

fangorn_first_party_image() {
    echo "$1/fangorn-$2-$3"
}

fangorn_chart_repo() {
    echo "fangorn-$1-helm"
}

fangorn_chart_repository() {
    echo "oci://$1/$(fangorn_chart_repo "$2")"
}

fangorn_chart_repository_for_prefix() {
    echo "oci://$1-helm"
}

# unmirrored_images <env> <region>: the operator-images.manifest images a deploy
# of the environment pulls (artifact_runs) that its ECR does not hold, one
# "<name> <repository>:<tag>" per line, with one describe-images call each. The
# tag is the ship tag (image_ship_tag), the one ECR holds a rebuild under. Any
# error but a missing image or repository (credentials, permissions,
# throttling) is printed and fails the call.
unmirrored_images() {
    local env="$1" region="$2" entry name _source tag repo out
    for entry in "${IMAGES[@]}"; do
        IFS='|' read -r name _source tag repo <<< "$entry"
        artifact_runs "$name" || continue
        tag="$(image_ship_tag "$name")" || return 1
        repo="$(fangorn_third_party_repo "$env" "$repo")"
        if ! out="$(aws ecr describe-images --region "$region" --repository-name "$repo" \
            --image-ids "imageTag=${tag}" 2>&1 >/dev/null)"; then
            case "$out" in
                *ImageNotFoundException*|*RepositoryNotFoundException*) echo "$name $repo:$tag" ;;
                *) echo "ERROR: cannot read ${repo}:${tag} from ECR: ${out}" >&2; return 1 ;;
            esac
        fi
    done
}
