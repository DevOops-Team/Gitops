"""GPU-326: validate rendered production Deployments without cluster access."""
import shutil
import subprocess
import unittest
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parents[1] / "onprem"
BUILD = ["kustomize", "build"] if shutil.which("kustomize") else ["kubectl", "kustomize"]


def render(app, overlay="onprem"):
    output = subprocess.check_output([*BUILD, str(ROOT / app / "overlays" / overlay)])
    return [r for r in yaml.safe_load_all(output) if r]


def spec(resources, kind):
    resource, = [r for r in resources if r and r["kind"] == kind]
    return resource["spec"]


class RolloutTest(unittest.TestCase):
    def test_rolling(self):
        for app in ("platform/frontend", "platform/backend", "controllers/dispatcher", "controllers/relocator"):
            with self.subTest(app=app):
                resources = render(app)
                d = spec(resources, "Deployment")
                self.assertEqual(d["replicas"], 3)
                self.assertEqual(d["strategy"], {
                    "type": "RollingUpdate", "rollingUpdate": {"maxSurge": 0, "maxUnavailable": 1},
                })
                self.assertEqual(d.get("minReadySeconds"), 10)
                self.assertEqual(d.get("progressDeadlineSeconds"), 180)
                self.assertTrue(d["template"]["spec"]["containers"][0].get("readinessProbe"))
                pdb = spec(resources, "PodDisruptionBudget")
                self.assertEqual(pdb["maxUnavailable"], 1)
                self.assertEqual(pdb["selector"], d["selector"])
                pod = d["template"]["spec"]
                terms = pod["affinity"]["podAntiAffinity"]["requiredDuringSchedulingIgnoredDuringExecution"]
                self.assertTrue(any(t["topologyKey"] == "kubernetes.io/hostname"
                                    and t["labelSelector"] == d["selector"] for t in terms))
                probe = pod["containers"][0]["readinessProbe"]
                self.assertTrue(any(key in probe for key in ("httpGet", "tcpSocket", "exec")))

    def test_recreate(self):
        for app in ("data/collector", "data/job-watcher", "controllers/recovery-controller"):
            with self.subTest(app=app):
                d = spec(render(app), "Deployment")
                self.assertEqual(d["strategy"], {"type": "Recreate"})
                if app.startswith("data/"):
                    self.assertEqual(d["replicas"], 1)


class StagingTest(unittest.TestCase):
    """GPU-326: 스테이징은 운영과 같은 롤링 조건 + 쓰기 경로 차단."""

    def test_same_rollout_as_production(self):
        for app in ("platform/frontend", "platform/backend"):
            with self.subTest(app=app):
                prod = spec(render(app), "Deployment")
                stage = spec(render(app, "staging"), "Deployment")
                for key in ("replicas", "strategy", "minReadySeconds", "progressDeadlineSeconds", "selector"):
                    self.assertEqual(stage[key], prod[key], key)
                self.assertEqual(stage["template"]["spec"]["affinity"], prod["template"]["spec"]["affinity"])

    def test_namespace(self):
        for app in ("platform/frontend", "platform/backend"):
            for r in render(app, "staging"):
                with self.subTest(app=app, kind=r["kind"], name=r["metadata"]["name"]):
                    expected = "training" if r["kind"] in ("Role", "RoleBinding") else "staging"
                    self.assertEqual(r["metadata"].get("namespace"), expected)

    def test_frontend_uses_staging_backend(self):
        env = spec(render("platform/frontend", "staging"), "Deployment")["template"]["spec"]["containers"][0]["env"]
        self.assertIn({"name": "BACKEND_URL", "value": "http://backend.staging.svc.cluster.local:8000"}, env)

    def test_backend_cannot_write(self):
        resources = render("platform/backend", "staging")
        pod = spec(resources, "Deployment")["template"]["spec"]
        # AWS 자격 · DB 비밀번호 등 Secret을 하나도 참조하지 않는다 (imagePullSecrets ghcr-pull만)
        dump = yaml.safe_dump(resources)
        self.assertNotIn("secretKeyRef", dump)
        self.assertNotIn("secretName", dump)
        self.assertFalse(pod.get("initContainers"))
        config, = [r for r in resources if r["kind"] == "ConfigMap"]
        self.assertEqual(config["data"]["KAFKA_BOOTSTRAP"], "")
        roles = [r for r in resources if r["kind"] in ("Role", "ClusterRole")]
        self.assertTrue(roles)
        for role in roles:
            for rule in role["rules"]:
                self.assertLessEqual(set(rule["verbs"]), {"get", "list", "watch"}, role["metadata"]["name"])
        bindings = [r for r in resources if r["kind"] in ("RoleBinding", "ClusterRoleBinding")]
        for b in bindings:
            self.assertEqual(b["subjects"], [{"kind": "ServiceAccount", "name": "backend", "namespace": "staging"}])


if __name__ == "__main__":
    unittest.main()
