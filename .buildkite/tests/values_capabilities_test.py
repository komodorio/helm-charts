import time

import yaml
import pytest

from config import BE_BASE_URL, NAMESPACE, RELEASE_NAME, API_KEY
from fixtures import setup_cluster, cleanup_agent_from_cluster  # noqa # pylint: disable=unused-import
from helpers.helm_helper import helm_agent_install, helm_agent_template, get_yaml_from_helm_template
from helpers.komodor_helper import query_backend, create_komodor_uid
from helpers.kubernetes_helper import find_pod_name_by_deployment
from helpers.utils import get_filename_as_cluster_name

CLUSTER_NAME = get_filename_as_cluster_name(__file__)


def wait_for_metrics(container_name, pod_name):
    start_time = int(time.time() * 1000) - 120_000  # two minutes ago
    for _ in range(300):  # ~5 minutes
        end_time = int(time.time() * 1000)
        url = (f"{BE_BASE_URL}/metrics/api/v1/fullMetrics/pod/{container_name}/cpu?"
               f"clusterName={CLUSTER_NAME}&namespace={NAMESPACE}&podName={pod_name}&"
               f"fromEpoch={start_time}&pageSize=1&timeWindow=1d&endTime={end_time}&"
               f"aggregationTypes=p96&aggregationTypes=p99")
        response = query_backend(url, agent_api_key=False)
        if response.json().get('request'):
            return response
        time.sleep(1)
    return None


def verify_metrics_response(response):
    assert response.status_code == 200, f"Failed to get metrics from metrics api, response: {response}"
    assert response.json().get('request'), f"Expected at least one item in the 'request', response: {response}"
    assert response.json().get(
        'avgUtilization'), f"Expected at least one item in the 'avgUtilization', response: {response}"


@pytest.mark.skip(reason="the public API has no pod metrics route")
def test_get_metrics(setup_cluster):
    output, exit_code = helm_agent_install(CLUSTER_NAME)
    assert exit_code == 0, f"Agent installation failed, output: {output}"

    deployment_name = f"{RELEASE_NAME}-komodor-agent"
    pod_name = find_pod_name_by_deployment(deployment_name, NAMESPACE)
    assert pod_name, "Failed to find pod by deployment name"

    response = wait_for_metrics("k8s-watcher", pod_name)
    assert response, "Failed to get metrics from metrics API"

    verify_metrics_response(response)


def test_disable_helm_capabilities():
    set_path = "capabilities.helm.enabled"
    value = "false"
    set_command = f"{set_path}={value}"

    configmap_name = "komodor-agent-config"
    configmap_data = get_yaml_from_helm_template(set_command, "ConfigMap", configmap_name, ["data"])

    agent_configuration_yaml = yaml.safe_load(configmap_data['komodor-k8s-watcher.yaml'])
    assert agent_configuration_yaml[
               'enableHelm'] == False, f"Expected enableHelm to be false, got: {agent_configuration_yaml['enableHelm']} "


def test_disable_actions_capabilities():
    set_path = "capabilities.actions"
    value = "false"
    set_command = f"{set_path}={value}"

    configmap_name = "komodor-agent-config"
    configmap_data = get_yaml_from_helm_template(set_command, "ConfigMap", configmap_name, ["data"])

    agent_configuration_yaml = yaml.safe_load(configmap_data['komodor-k8s-watcher.yaml'])

    assert not agent_configuration_yaml['actions'][
        'basic'], f"Expected actions.basic to be false, got: {agent_configuration_yaml['actions']['basic']}"
    assert not agent_configuration_yaml['actions'][
        'advanced'], f"Expected actions.basic to be false, got: {agent_configuration_yaml['actions']['basic']}"
    assert not agent_configuration_yaml['actions'][
        'podExec'], f"Expected actions.basic to be false, got: {agent_configuration_yaml['actions']['basic']}"
    assert not agent_configuration_yaml['actions'][
        'portforward'], f"Expected actions.basic to be false, got: {agent_configuration_yaml['actions']['basic']}"


def test_log_redact_multiline():
    values_file = '''
  capabilities:
    logs:
      logsNamespacesDenylist: 
        - 'kube-system'
        - 'banana'
      redact:
        - "password"
        - "session"
    '''

    configmap_name = "komodor-agent-config"
    configmap_data = get_yaml_from_helm_template("test=test", "ConfigMap", configmap_name,
                                                 ["data"], values_file=values_file)




    agent_configuration_yaml = yaml.safe_load(configmap_data['komodor-k8s-watcher.yaml'])


    assert len(agent_configuration_yaml['redactLogs']) == 2, f"Expected two items in the 'redactLogs', got: {agent_configuration_yaml['redactLogs']}"
    assert len(agent_configuration_yaml['logsNamespacesDenylist']) == 2, f"Expected two items in the 'logsNamespacesDenylist', got: {agent_configuration_yaml['logsNamespacesDenylist']}"


def render_tasks_settings(set_flag=""):
    output, exit_code = helm_agent_template(additional_settings=set_flag)
    assert exit_code == 0, f"helm template failed, output: {output}"
    docs = [doc for doc in yaml.safe_load_all(output) if isinstance(doc, dict)]

    config_map = next(d for d in docs if d["kind"] == "ConfigMap" and d["metadata"]["name"] == "komodor-agent-config")
    agent_config = yaml.safe_load(config_map["data"]["komodor-k8s-watcher.yaml"])

    deployment = next(d for d in docs if d["kind"] == "Deployment"
                      and d["metadata"]["name"] == f"{RELEASE_NAME}-komodor-agent")
    watcher = next(c for c in deployment["spec"]["template"]["spec"]["containers"] if c["name"] == "k8s-watcher")
    env_values = [e.get("value") for e in watcher["env"] if e["name"] == "KOMOKW_ENABLE_AGENT_TASK_EXECUTION"]
    return agent_config["enableAgentTaskExecution"], env_values


@pytest.mark.parametrize("set_flag", [
    "",
    "--set capabilities.tasks.enabled=true",
    # what --reuse-values from a chart without this key renders with
    "--set capabilities.tasks.enabled=null",
])
def test_agent_tasks_stay_on_and_remote_config_stays_in_control(set_flag):
    config_value, env_values = render_tasks_settings(set_flag)
    assert config_value is True
    assert env_values == [], "a pinned env var would stop remote config from deciding"


@pytest.mark.parametrize("set_flag", [
    "--set capabilities.tasks.enabled=false",
    "--set-string capabilities.tasks.enabled=false",
    "--set-string capabilities.tasks.enabled=False",
])
def test_disable_agent_tasks(set_flag):
    config_value, env_values = render_tasks_settings(set_flag)
    assert config_value is False
    assert env_values == ["false"], "without the env var, remote config can turn tasks back on"
