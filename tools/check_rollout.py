"""GPU-326: validate rendered production Deployments without cluster access."""
import shutil
import subprocess
import unittest
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parents[1] / "onprem"
BUILD = ["kustomize", "build"] if shutil.which("kustomize") else ["kubectl", "kustomize"]


def render(app):
    output = subprocess.check_output([*BUILD, str(ROOT / app / "overlays/onprem")])
    return list(yaml.safe_load_all(output))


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


if __name__ == "__main__":
    unittest.main()
