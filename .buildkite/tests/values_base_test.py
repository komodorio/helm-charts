from base64 import b64encode

import pytest
import yaml

from config import API_KEY_B64, NAMESPACE, RELEASE_NAME
from helpers.utils import cmd, get_filename_as_cluster_name
from helpers.helm_helper import helm_agent_install, helm_agent_template, get_yaml_from_helm_template
from helpers.kubernetes_helper import create_namespace, create_secret, create_service_account
from fixtures import setup_cluster, kube_client, cleanup_agent_from_cluster

CLUSTER_NAME = get_filename_as_cluster_name(__file__)


def test_override_image_tag():
    set_path = "components.komodorAgent.networkMapper.image.tag"
    value = "13"
    set_command = f"{set_path}={value}"

    deployment_name = f"{RELEASE_NAME}-komodor-agent"
    deployment_containers = get_yaml_from_helm_template(set_command, "Deployment", deployment_name, "spec.template.spec.containers")

    for container in deployment_containers:
        if container["name"] == "network-mapper":
            assert value in container["image"], f"Expected {value} in image {container['image']}"


def test_override_image_name():
    set_path = "components.komodorAgent.watcher.image.name"
    value = "other-image-name"
    set_command = f"{set_path}={value}"

    deployment_name = f"{RELEASE_NAME}-komodor-agent"
    deployment_containers = get_yaml_from_helm_template(set_command, "Deployment", deployment_name, "spec.template.spec.containers")

    for container in deployment_containers:
        if container["name"] == "k8s-watcher":
            assert value in container["image"], f"Expected {value} in image {container['image']}"




def test_api_key_from_secret(setup_cluster, kube_client):
    cmd(f"kubectl delete namespace {NAMESPACE}")
    create_namespace(kube_client, NAMESPACE)
    create_secret(kube_client, NAMESPACE, "api-secret", {"apiKey": API_KEY_B64})
    output, exit_code = helm_agent_install(None, f"--set apiKeySecret=api-secret --set clusterName={CLUSTER_NAME}")
    assert exit_code == 0, f"helm install failed, output: {output}"



def test_use_existing_service_account(setup_cluster, kube_client):
    create_namespace(kube_client, NAMESPACE)
    service_account_name = "test-service-account"
    create_service_account(service_account_name, NAMESPACE)

    output, exit_code = helm_agent_install(CLUSTER_NAME, additional_settings=f"--set serviceAccount.create=false "
                                                                             f"--set serviceAccount.name={service_account_name}")
    assert exit_code == 0, f"Agent installation failed, output: {output}"


def test_override_image_default_pull_policy():
    set_command = "pullPolicy=Always"

    deployment_name = f"{RELEASE_NAME}-komodor-agent"
    daemonset_name = f"{RELEASE_NAME}-komodor-agent-daemon"

    deployment_containers = get_yaml_from_helm_template(set_command, "Deployment", deployment_name, "spec.template.spec.containers")
    daemonset_containers = get_yaml_from_helm_template(set_command, "DaemonSet", daemonset_name, "spec.template.spec.containers")

    for container in deployment_containers:
        assert container[
                   "imagePullPolicy"] == "Always", f"imagePullPolicy is not set to: Always in deployment {deployment_name}"

    for container in daemonset_containers:
        assert container[
                   "imagePullPolicy"] == "Always", f"imagePullPolicy is not set to: Always in daemonset {daemonset_name}"


def test_image_pull_secret_for_service_account():
    set_path = "imagePullSecret"
    value = "other-image-name"
    set_command = f"{set_path}={value}"

    service_account_name = f'{RELEASE_NAME}-komodor-agent'
    image_pull_secret = get_yaml_from_helm_template(set_command, "ServiceAccount", service_account_name, "imagePullSecrets")

    assert image_pull_secret[0]["name"] == value, f"Expected {value} in imagePullSecrets {image_pull_secret[0]['name']}"


# Not API_KEY: in CI it is a real key, and a failed assertion prints the values it compared.
FAKE_API_KEY = "fake-agent-key"
FAKE_PUBLIC_API_KEY = "fake-public-api-key"
ALL_SECRETS_VALUES = f"""
publicApiKey: {FAKE_PUBLIC_API_KEY}
proxy:
  http: http://proxy-user:http-p@ss@proxy.example:8080
  https: proxy-user:https-pass@proxy.example:8443
capabilities:
  klaudiaIntegrationSync:
    enabled: true
  kubectlProxy:
    enabled: true
  admissionController:
    webhookServer:
      staticTlsCertData:
        tlsCert: ZmFrZS1jZXJ0
        tlsKey: ZmFrZS1rZXk=
        caCert: ZmFrZS1jYQ==
"""


def render(values_file="", settings=""):
    output, exit_code = helm_agent_template(additional_settings=f"--set apiKey={FAKE_API_KEY} {settings}",
                                            values_file=values_file)
    assert exit_code == 0, f"helm template failed, output: {output}"
    return [doc for doc in yaml.safe_load_all(output) if doc]


def find(documents, kind, name):
    return next(doc for doc in documents if doc["kind"] == kind and doc["metadata"]["name"] == name)


def installed_values(documents):
    return yaml.safe_load(find(documents, "ConfigMap", "komodor-agent-config")["data"]["installed-values.yaml"])


def test_credentials_are_not_written_to_any_configmap():
    config_maps = [doc for doc in render(ALL_SECRETS_VALUES) if doc["kind"] == "ConfigMap"]
    assert len(config_maps) > 1

    for config_map in config_maps:
        for secret in (FAKE_API_KEY, FAKE_PUBLIC_API_KEY, "http-p@ss", "https-pass", "ZmFrZS1rZXk="):
            assert secret not in yaml.safe_dump(config_map), f"{secret} found in {config_map['metadata']['name']}"


def test_installed_values_mask_only_the_credentials():
    values = installed_values(render(ALL_SECRETS_VALUES))

    assert values["apiKey"] == "REDACTED"
    assert values["publicApiKey"] == "REDACTED"
    assert values["proxy"]["http"] == "http://REDACTED@proxy.example:8080"
    assert values["proxy"]["https"] == "REDACTED@proxy.example:8443"
    assert values["capabilities"]["admissionController"]["webhookServer"]["staticTlsCertData"] == {
        "tlsCert": "ZmFrZS1jZXJ0", "tlsKey": "REDACTED", "caCert": "ZmFrZS1jYQ=="}


def test_installed_values_keep_unset_credentials_and_plain_proxy():
    values = installed_values(render(settings="--set apiKey=null --set apiKeySecret=my-secret "
                                              "--set proxy.https=https://proxy.example:8443"))

    assert values.get("apiKey") is None
    assert values["apiKeySecret"] == "my-secret"
    assert values.get("publicApiKey") is None
    assert values["proxy"].get("http") is None
    assert values["proxy"]["https"] == "https://proxy.example:8443"


def test_other_resources_get_the_real_credentials():
    documents = render(ALL_SECRETS_VALUES, "--set proxy.enabled=true")

    assert find(documents, "Secret", "komodor-agent-secret")["data"]["apiKey"] == b64encode(FAKE_API_KEY.encode()).decode()
    deployment = find(documents, "Deployment", f"{RELEASE_NAME}-komodor-agent")
    watcher = next(c for c in deployment["spec"]["template"]["spec"]["containers"] if c["name"] == "k8s-watcher")
    env = {e["name"]: e.get("value") for e in watcher["env"]}
    assert env["KOMOKW_HTTP_PROXY"] == "http://proxy-user:http-p@ss@proxy.example:8080"


@pytest.mark.parametrize("key", ["apiKey", "publicApiKey"])
def test_pods_restart_when_a_key_changes(key):
    # The keys are env vars, and the masked ConfigMap is the same for every key.
    before, same, after = (render(ALL_SECRETS_VALUES, f"--set {key}={value}") for value in ("key-1", "key-1", "key-2"))
    assert installed_values(before) == installed_values(after)

    for kind, name in (("Deployment", f"{RELEASE_NAME}-komodor-agent"),
                       ("DaemonSet", f"{RELEASE_NAME}-komodor-agent-daemon"),
                       ("DaemonSet", f"{RELEASE_NAME}-komodor-agent-daemon-windows")):
        checksum, same_checksum, new_checksum = (
            find(documents, kind, name)["spec"]["template"]["metadata"]["annotations"]["checksum/credentials"]
            for documents in (before, same, after))
        assert checksum == same_checksum, f"{name} restarts without a change"
        assert checksum != new_checksum, f"{name} keeps the old {key}"
