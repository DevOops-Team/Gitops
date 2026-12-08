import importlib.util
import json
import os
from pathlib import Path
import unittest
from unittest.mock import patch

spec = importlib.util.spec_from_file_location("bootstrap_operator", Path(__file__).with_name("bootstrap_operator.py"))
bootstrap = importlib.util.module_from_spec(spec)
spec.loader.exec_module(bootstrap)


class BootstrapTests(unittest.TestCase):
    def test_only_seeds_vault_with_cas_zero(self):
        calls = []
        def run(*args, data=None):
            calls.append(args)
            if args[:3] == ("kubectl", "config", "current-context"):
                return "manager\n"
            if args[:3] == ("openssl", "passwd", "-apr1"):
                return "$apr1$test$hash\n"
            if args[:3] == ("vault", "kv", "put"):
                self.assertIn("-cas=0", args)
                values = json.loads(Path(args[-1][1:]).read_text())
                self.assertEqual(set(values), {"backend-token", "htpasswd"})
                self.assertEqual(len(values["backend-token"]), 64)
                self.assertEqual(values["htpasswd"], "operator:$apr1$test$hash\n")
            return ""
        with patch.dict(os.environ, {"VAULT_ADDR": "https://vault.example", "VAULT_SKIP_VERIFY": ""}), patch.object(bootstrap, "run", side_effect=run), patch("builtins.input", side_effect=["manager", "operator"]), patch.object(bootstrap.getpass, "getpass", return_value="long-test-password"), patch("builtins.print") as output:
            bootstrap.main()
        self.assertFalse(any(c[:2] == ("kubectl", "create") for c in calls))
        self.assertNotIn("long-test-password", str(output.call_args_list))
        self.assertNotIn("$apr1$test$hash", str(output.call_args_list))

    def test_existing_secret_stops_before_vault_writes(self):
        with patch.dict(os.environ, {"VAULT_ADDR": "https://vault.example", "VAULT_SKIP_VERIFY": ""}), patch.object(bootstrap, "run", side_effect=["manager", "secret/hold-operator"]) as run, patch("builtins.input", return_value="manager"), patch("builtins.print"), self.assertRaises(SystemExit):
            bootstrap.main()
        self.assertEqual(run.call_count, 2)

    def test_tls_skip_rejected_before_credentials(self):
        with patch.dict(os.environ, {"VAULT_ADDR": "https://vault.example", "VAULT_SKIP_VERIFY": "true"}), patch.object(bootstrap, "run") as run, self.assertRaises(SystemExit):
            bootstrap.main()
        run.assert_not_called()


if __name__ == "__main__":
    unittest.main()
