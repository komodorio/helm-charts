#!/bin/bash -x

# Script to generate release notes from PR comments for Helm Chart and Agent repositories

source "$(dirname "$0")/common.sh"

# General Configuration
REPO_OWNER="komodorio"

# Helm-chart Repository Configuration
HELM_CHART_REPO="helm-charts"
CHART="komodor-agent"

# Helm Chart Version Information
HELM_CHART_REPO_GA_TAG="${CHART}/$(buildkite-agent meta-data get ${CHART}-ga-version)"
HELM_CHART_REPO_RC_TAG="${CHART}/$(buildkite-agent meta-data get ${CHART}-version)"
AGENT_VERSION=$(buildkite-agent meta-data get "agent-version")

# Agent Repository Configuration
AGENT_REPO="komodor-agent"
AC_REPO="admission-controller"

git config pull.rebase false
git fetch --tags
git pull --depth=50

# Fetch the last two tags from the additional repository
AGENT_REPO_GA_TAG=$(git show "${HELM_CHART_REPO_GA_TAG}":charts/komodor-agent/Chart.yaml | grep appVersion | awk '{print $2}') # agent version in helm ga version
AGENT_REPO_RC_TAG=$(git show "${HELM_CHART_REPO_RC_TAG}":charts/komodor-agent/Chart.yaml | grep appVersion | awk '{print $2}') # agent version in helm rc version

AC_REPO_GA_TAG=$(git show "${HELM_CHART_REPO_GA_TAG}":charts/komodor-agent/values.yaml | grep admissionControllerVersion: | awk '{print $3}') # admission controller version in helm ga version
AC_REPO_RC_TAG=$(git show "${HELM_CHART_REPO_RC_TAG}":charts/komodor-agent/values.yaml | grep admissionControllerVersion: | awk '{print $3}') # admission controller version in helm rc version

collect_pr_title() {
    local repo=$1
    local pr_number=$2
    echo "Processing PR #$pr_number from $repo"

    local pr_title
    pr_title=$(gh pr view "$pr_number" --repo "$REPO_OWNER/$repo" --json title -q .title)

    # Format and append the PR title with a link to the PR
    echo "* [${pr_title}](https://github.com/${REPO_OWNER}/${repo}/pull/${pr_number})" >> release_notes.txt
}

process_repository() {
    local repo=$1
    local tag1=$2
    local tag2=$3
    local section_title=$4

    echo -e "\n## ${section_title}" >> release_notes.txt

    # Collect comments from PRs between the two tags
    local commit_messages
    commit_messages=$(gh api repos/"$REPO_OWNER"/"$repo"/compare/"$tag1"..."$tag2" --jq '.commits[].commit.message')

    for msg in $commit_messages; do
        # Extract PR number from commit message e.g. "#123"
        if [[ $msg =~ \#([0-9]+) ]]; then
            local pr_number=${BASH_REMATCH[1]}
            collect_pr_title "$repo" "$pr_number"
        fi
    done
}

add_images_to_release() {
    local dir images image digest
    dir=$(mktemp -d) || return 1
    # Read the chart from the release tag, because master can be newer.
    git archive "$HELM_CHART_REPO_RC_TAG" charts/komodor-agent | tar -x -C "$dir" || return 1
    images=$(chart_images "$dir/charts/komodor-agent") || return 1

    echo -e "\n## Images" >> release_notes.txt
    for image in $images; do
        if [[ "$image" == public.ecr.aws/komodor-public/* ]]; then
            digest=$(regctl image digest "$image") || return 1
            image="${image}@${digest}"
        fi
        echo "* $image" >> release_notes.txt
    done
}

add_chart_digests_to_release() {
    local version file oci_chart oci_digest
    version="${HELM_CHART_REPO_RC_TAG#*/}"
    file=$(mktemp) || return 1
    curl -fsSL --retry 3 -m 60 -o "$file" "https://helm-charts.komodor.io/${CHART}/${CHART}-${version}.tgz" || return 1
    oci_chart="registry-1.docker.io/komodorio/${CHART}:${version}"
    oci_digest=$(regctl image digest "$oci_chart") || return 1

    {
        echo -e "\n## Chart digests"
        echo "* ${CHART}-${version}.tgz: sha256:$(sha256sum < "$file" | awk '{print $1}')"
        echo "* oci://${oci_chart}: ${oci_digest}"
    } >> release_notes.txt
}

# Prints a one-hour token that can only write to the helm-charts repository.
create_release_token() {
    local now header payload signature
    b64url() { openssl base64 -A | tr '+/' '-_' | tr -d '='; }

    now=$(date +%s)
    header=$(printf '{"alg":"RS256","typ":"JWT"}' | b64url)
    payload=$(printf '{"iat":%d,"exp":%d,"iss":"%s"}' "$((now - 60))" "$((now + 300))" "$RELEASE_APP_ID" | b64url)
    signature=$(printf '%s.%s' "$header" "$payload" |
        openssl dgst -sha256 -sign <(openssl base64 -d -A <<<"$RELEASE_APP_PRIVATE_KEY") | b64url)

    # The header comes from stdin, so the JWT is not visible in the process list.
    # -q skips .curlrc, so no local setting can change how this request is sent.
    curl -q -fsS -m 30 -X POST -H @- \
        -d "{\"repositories\":[\"${HELM_CHART_REPO}\"],\"permissions\":{\"contents\":\"write\"}}" \
        "https://api.github.com/app/installations/${RELEASE_APP_INSTALLATION_ID}/access_tokens" \
        <<<"Authorization: Bearer ${header}.${payload}.${signature}" |
        python3 -c 'import json, sys; print(json.load(sys.stdin)["token"])'
}

add_verify_section_to_release() {
    cat >> release_notes.txt <<EOF

## Verify the images
Komodor signs the \`public.ecr.aws/komodor-public\` images in this chart with [cosign](https://github.com/sigstore/cosign). To verify an image, use cosign v3:
\`\`\`bash
cosign verify \\
  --certificate-identity ${SIGNER_IDENTITY} \\
  --certificate-oidc-issuer ${SIGNER_ISSUER} \\
  public.ecr.aws/komodor-public/komodor-agent:${AGENT_REPO_RC_TAG}
\`\`\`
EOF
}

########################
# Main Execution Block #
########################

# Initialize release notes file
echo "## Helm Chart Updates" > release_notes.txt
echo "Chart versions: \`${HELM_CHART_REPO_GA_TAG}\` -> \`${HELM_CHART_REPO_RC_TAG}\`" >> release_notes.txt
echo "Agent versions: \`${AGENT_REPO_GA_TAG}\` -> \`${AGENT_REPO_RC_TAG}\`" >> release_notes.txt
echo "Admission Controller versions: \`${AC_REPO_GA_TAG}\` -> \`${AC_REPO_RC_TAG}\`" >> release_notes.txt

# Process Helm Chart Repository
process_repository "$HELM_CHART_REPO" "$HELM_CHART_REPO_GA_TAG" "$HELM_CHART_REPO_RC_TAG" "Helm Chart Updates"

# Process Agent Repository
process_repository "$AGENT_REPO" "$AGENT_REPO_GA_TAG" "$AGENT_REPO_RC_TAG" "Agent Updates"

# Process Admission Controller Repository
# admission-controller git tags are v-prefixed (since v0.1.72); the chart and image versions are bare
process_repository "$AC_REPO" "v${AC_REPO_GA_TAG}" "v${AC_REPO_RC_TAG}" "Admission Controller Updates"

add_images_to_release || { echo "Failed to list the images and their digests" >&2; exit 1; }
add_chart_digests_to_release || { echo "Failed to get the chart digests" >&2; exit 1; }
add_verify_section_to_release

# Tracing is off from here, because it would print the token.
{ set +x; } 2>/dev/null
RELEASE_TOKEN=$(create_release_token) || { echo "Failed to get a GitHub token for the release" >&2; exit 1; }

# Create a pre-release on GitHub with the collected comments
GH_TOKEN="$RELEASE_TOKEN" gh release create "$HELM_CHART_REPO_RC_TAG" --title "${HELM_CHART_REPO_RC_TAG}" --notes-file release_notes.txt --draft
