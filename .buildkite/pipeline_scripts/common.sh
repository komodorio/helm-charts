#!/usr/bin/env bash

get_current_version() {
    grep 'version:' charts/"${1}"/Chart.yaml | awk '{print $2}' | tr '.' '-'
}

increment_version() {
    echo "${1}" | awk -F- '{$NF = $NF + 1;} 1' | sed 's/ /-/g'
}

COSIGN_VERSION="v3.1.3"
COSIGN_SHA256="4629c757b7618056f8ddd7e2625ae9fdd94c0372a65049520bc7d9df9efc7f71"
# Customers verify against this identity. Renaming the pipeline breaks their policies.
SIGNER_IDENTITY="https://buildkite.com/komodor/helm-charts-release"
SIGNER_ISSUER="https://agent.buildkite.com"

install_cosign() {
    local dir
    dir=$(mktemp -d) || return 1
    curl -fsSL --retry 3 -o "$dir/cosign" \
        "https://github.com/sigstore/cosign/releases/download/${COSIGN_VERSION}/cosign-linux-amd64" || return 1
    echo "${COSIGN_SHA256}  $dir/cosign" | sha256sum -c - || return 1
    chmod +x "$dir/cosign"
    export PATH="$dir:$PATH"
}

verify_image() {
    cosign verify --certificate-identity "$SIGNER_IDENTITY" --certificate-oidc-issuer "$SIGNER_ISSUER" "$1" >/dev/null
}

# Prints every image that the komodor-agent chart in the given directory can use.
chart_images() {
    local manifests
    # Turn on the optional components, so that their images are listed whatever the defaults are.
    manifests=$(helm template komodor-agent "$1" --set apiKey=x --set clusterName=x \
        --set capabilities.admissionController.enabled=true \
        --set capabilities.kubectlProxy.enabled=true) || return 1
    sed -nE 's/^ *(- )?image: *"?([^" ]+)"?.*/\2/p' <<<"$manifests" | sort -u
}

# Signs every Komodor image that the komodor-agent chart in the working tree can use.
sign_chart_images() {
    local images image digest
    images=$(chart_images charts/komodor-agent) || return 1
    images=$(grep '^public.ecr.aws/komodor-public/' <<<"$images" || true)
    [ -n "$images" ] || { echo "ERROR: the chart renders no Komodor images" >&2; return 1; }

    for image in $images; do
        digest=$(regctl image digest "$image") || return 1
        image="${image%:*}@${digest}"
        if verify_image "$image" 2>/dev/null; then
            echo "Already signed: $image"
            continue
        fi
        cosign sign --yes "$image" || return 1
        # The registry can take a few seconds to list a new signature.
        verify_image "$image" || { sleep 10; verify_image "$image"; } || return 1
        echo "Signed: $image"
    done
}
