import base64
import json

import pytest
import yaml

from config import API_KEY, CHART_PATH
from fixtures import setup_cluster
from helpers.helm_helper import get_yaml_from_helm_template
from helpers.utils import cmd

TLS_SECRET_NAME = "komodor-admission-controller-tls"

FAKE_TLS_CERT = base64.b64encode(b"test-tls-cert").decode()
FAKE_TLS_KEY = base64.b64encode(b"test-tls-key").decode()
FAKE_CA_CERT = base64.b64encode(b"test-ca-cert").decode()


def test_static_tls_cert_data_uses_provided_values():
    values_file = f"""
capabilities:
  admissionController:
    enabled: true
    webhookServer:
      staticTlsCertData:
        tlsCert: "{FAKE_TLS_CERT}"
        tlsKey: "{FAKE_TLS_KEY}"
        caCert: "{FAKE_CA_CERT}"
"""
    secret_data = get_yaml_from_helm_template("test=test", "Secret", TLS_SECRET_NAME, ["data"], values_file=values_file)

    assert secret_data["tls.crt"] == FAKE_TLS_CERT, f"Expected tls.crt={FAKE_TLS_CERT}, got: {secret_data['tls.crt']}"
    assert secret_data["tls.key"] == FAKE_TLS_KEY, f"Expected tls.key={FAKE_TLS_KEY}, got: {secret_data['tls.key']}"
    assert secret_data["ca.crt"] == FAKE_CA_CERT, f"Expected ca.crt={FAKE_CA_CERT}, got: {secret_data['ca.crt']}"


def test_static_tls_cert_data_partial_falls_through_to_generation():
    # Only one of three fields set — should fall through to cert generation without crashing
    values_file = f"""
capabilities:
  admissionController:
    enabled: true
    webhookServer:
      staticTlsCertData:
        tlsCert: "{FAKE_TLS_CERT}"
"""
    secret_data = get_yaml_from_helm_template("test=test", "Secret", TLS_SECRET_NAME, ["data"], values_file=values_file)

    assert secret_data["tls.crt"] != FAKE_TLS_CERT, "Expected tls.crt to be generated, not the fake value"
    assert secret_data["tls.key"] != FAKE_TLS_KEY, "Expected tls.key to be generated, not the fake value"
    assert secret_data["ca.crt"] != FAKE_CA_CERT, "Expected ca.crt to be generated, not the fake value"


def test_static_tls_cert_data_null_does_not_crash():
    # staticTlsCertData explicitly null — should fall through to cert generation without crashing
    values_file = """
capabilities:
  admissionController:
    enabled: true
    webhookServer:
      staticTlsCertData:
"""
    secret_data = get_yaml_from_helm_template("test=test", "Secret", TLS_SECRET_NAME, ["data"], values_file=values_file)

    assert secret_data["tls.crt"] != FAKE_TLS_CERT, "Expected tls.crt to be generated, not the fake value"
    assert secret_data["tls.key"] != FAKE_TLS_KEY, "Expected tls.key to be generated, not the fake value"
    assert secret_data["ca.crt"] != FAKE_CA_CERT, "Expected ca.crt to be generated, not the fake value"


def test_static_tls_key_is_not_written_to_the_installed_values_configmap():
    values_file = f"""
capabilities:
  admissionController:
    webhookServer:
      staticTlsCertData:
        tlsCert: "{FAKE_TLS_CERT}"
        tlsKey: "{FAKE_TLS_KEY}"
        caCert: "{FAKE_CA_CERT}"
"""
    config = get_yaml_from_helm_template("test=test", "ConfigMap", "komodor-agent-config", ["data"],
                                         values_file=values_file)
    assert FAKE_TLS_KEY not in config["installed-values.yaml"]
    webhook_server = yaml.safe_load(config["installed-values.yaml"])["capabilities"]["admissionController"]["webhookServer"]
    assert webhook_server["staticTlsCertData"] == {"tlsCert": FAKE_TLS_CERT, "tlsKey": "REDACTED", "caCert": FAKE_CA_CERT}


class TestGeneratedCertAcrossUpgrades:
    """`lookup` only returns the existing Secret when helm talks to a cluster, so these tests need one."""

    NAMESPACE = "test-ac-certs"
    REUSE_FLAG = "capabilities.admissionController.webhookServer.reuseGeneratedTlsSecret"

    @pytest.fixture(scope="class", autouse=True)
    def release(self, setup_cluster):
        # One install for the class: each test compares the state before and after its own upgrade.
        self.helm("install", "--create-namespace")

    def helm(self, command, extra=""):
        # No --wait: only the applied objects matter here, not whether the agent runs.
        output, exit_code = cmd(
            f"helm {command} ac-certs {CHART_PATH} --namespace={self.NAMESPACE} "
            f"--set apiKey={API_KEY} --set clusterName=ac-certs --set communications.serverHost=http://127.0.0.1:9 {extra}")
        assert exit_code == 0, f"helm {command} failed, output: {output}"

    def get(self, resource):
        output, exit_code = cmd(f"kubectl get {resource} --namespace={self.NAMESPACE} -o json", silent=True)
        assert exit_code == 0, f"kubectl get {resource} failed, output: {output}"
        return json.loads(output)

    def state(self):
        certs = self.get(f"secret {TLS_SECRET_NAME}")["data"]
        deployments = self.get("deployment -l app.kubernetes.io/instance=ac-certs")["items"]
        template = next(d for d in deployments if "admission-controller" in d["metadata"]["name"])["spec"]["template"]
        webhooks = [
            webhook
            for config in self.get("mutatingwebhookconfiguration")["items"]
            for webhook in config["webhooks"]
            if webhook["clientConfig"].get("service", {}).get("namespace") == self.NAMESPACE
        ]
        assert webhooks, "no admission webhooks found"
        assert {w["clientConfig"]["caBundle"] for w in webhooks} == {certs["ca.crt"]}, "caBundle must match the Secret"
        return certs, template

    def test_upgrade_with_unchanged_values_keeps_cert_and_pod_template(self):
        before = self.state()
        self.helm("upgrade")
        assert self.state() == before

    def test_upgrade_with_new_api_key_restarts_the_pods_and_keeps_the_cert(self):
        # The key is an env var from a Secret, so running pods keep the old one until they restart.
        certs, template = self.state()
        self.helm("upgrade", "--set apiKey=11111111-1111-1111-1111-111111111111")
        new_certs, new_template = self.state()
        assert new_certs == certs
        assert new_template != template

    def test_upgrade_regenerates_cert_when_reuse_is_disabled(self):
        certs, template = self.state()
        self.helm("upgrade", f"--set {self.REUSE_FLAG}=false")
        new_certs, new_template = self.state()
        assert new_certs["tls.crt"] != certs["tls.crt"]
        assert new_template != template

    def test_static_cert_takes_priority_over_existing_secret(self):
        self.helm("upgrade", " ".join(
            f"--set capabilities.admissionController.webhookServer.staticTlsCertData.{key}={value}"
            for key, value in {"tlsCert": FAKE_TLS_CERT, "tlsKey": FAKE_TLS_KEY, "caCert": FAKE_CA_CERT}.items()))
        certs, _ = self.state()
        assert certs == {"tls.crt": FAKE_TLS_CERT, "tls.key": FAKE_TLS_KEY, "ca.crt": FAKE_CA_CERT}
