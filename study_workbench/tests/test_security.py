from __future__ import annotations

import json
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch


APP_DIR = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(APP_DIR))

import server  # noqa: E402
import workbench.app.services as services  # noqa: E402
from workbench.llm.client import ModelError  # noqa: E402
from workbench.platform.security import (
    KeychainSecretStore,
    LocalRequestGuard,
    SecurityError,
    hydrate_model_secrets,
)


class LocalRequestGuardTests(unittest.TestCase):
    def setUp(self):
        self.guard = LocalRequestGuard(
            session_token="test-session-token",
            allowed_hosts={"127.0.0.1"},
        )

    def test_host_origin_and_write_token_are_enforced(self):
        self.guard.validate_request(
            "GET",
            {"Host": "127.0.0.1:8765"},
            8765,
        )
        with self.assertRaises(SecurityError):
            self.guard.validate_request(
                "GET",
                {"Host": "attacker.example:8765"},
                8765,
            )
        with self.assertRaises(SecurityError):
            self.guard.validate_request(
                "GET",
                {
                    "Host": "127.0.0.1:8765",
                    "Origin": "https://attacker.example",
                },
                8765,
            )
        with self.assertRaises(SecurityError):
            self.guard.validate_request(
                "POST",
                {"Host": "127.0.0.1:8765"},
                8765,
            )
        self.guard.validate_request(
            "POST",
            {
                "Host": "127.0.0.1:8765",
                "Origin": "http://127.0.0.1:8765",
                "X-Workbench-Client": "periodical-workbench-web",
                "Cookie": "periodical_workbench_session=test-session-token",
            },
            8765,
        )
        self.assertIn("HttpOnly", self.guard.cookie_header())
        self.assertIn("SameSite=Strict", self.guard.cookie_header())


class KeychainSecretStoreTests(unittest.TestCase):
    @patch.object(KeychainSecretStore, "available", True)
    def test_keychain_round_trip_and_hydration_without_filesystem_secret(self):
        values = {}

        def runner(args, **kwargs):
            class Result:
                pass

            result = Result()
            result.stdout = ""
            result.returncode = 0
            command = args[1]
            account = args[args.index("-a") + 1]
            if command == "add-generic-password":
                values[account] = str(kwargs.get("input") or "").rstrip("\r\n")
            elif command == "find-generic-password":
                if account not in values:
                    result.returncode = 44
                result.stdout = values.get(account, "")
            elif command == "delete-generic-password":
                if account not in values:
                    result.returncode = 44
                values.pop(account, None)
            return result

        with tempfile.TemporaryDirectory() as temporary:
            store = KeychainSecretStore(runner=runner)
            self.assertTrue(store.store("model-one", "secret-value")["stored"])
            self.assertEqual(store.get("model-one"), "secret-value")
            hydrated = hydrate_model_secrets(
                {
                    "api_key": "",
                    "keychain_account": "model-one",
                    "model": "test-model",
                },
                store,
            )
            self.assertEqual(hydrated["api_key"], "secret-value")
            self.assertEqual(list(Path(temporary).iterdir()), [])
            self.assertTrue(store.delete("model-one")["deleted"])
            self.assertEqual(store.get("model-one"), "")


class BudgetGovernanceTests(unittest.TestCase):
    def test_mixed_currencies_produce_separate_budget_violations(self):
        class Ledger:
            @staticmethod
            def today_total(currency):
                return {"USD": 1.0, "CNY": 10.0}.get(currency, 0.0)

        chain = [
            {
                "currency": "USD",
                "task_budget": 4.0,
                "daily_budget": 5.0,
            },
            {
                "currency": "CNY",
                "task_budget": 50.0,
                "daily_budget": 60.0,
            },
        ]
        estimate = {
            "currencies": {
                "USD": {"maximum": 6.0},
                "CNY": {"maximum": 70.0},
            }
        }
        ctx = SimpleNamespace(usage_ledger=Ledger())
        with self.assertRaises(ModelError) as raised:
            services.enforce_budget(ctx, chain, estimate, {}, {})
        details = json.loads(raised.exception.details)
        self.assertEqual(set(details["currencies"]), {"USD", "CNY"})
        self.assertEqual(details["currency"], "")
        self.assertEqual(len(details["violations"]), 4)
        self.assertEqual(
            {item["currency"] for item in details["violations"]},
            {"USD", "CNY"},
        )

    def test_batch_preview_keeps_currencies_separate(self):
        class Ledger:
            @staticmethod
            def today_total(currency):
                return 0.0

        estimated_rows = [
            {"currencies": {"USD": {"maximum": 3.0}}},
            {"currencies": {"CNY": {"maximum": 70.0}}},
        ]
        estimate_chains = [
            [{"currency": "USD", "daily_budget": 5.0}],
            [{"currency": "CNY", "daily_budget": 60.0}],
        ]
        ctx = SimpleNamespace(usage_ledger=Ledger())
        currencies, violations = services.batch_budget_violations(
            ctx,
            estimated_rows,
            estimate_chains,
            {},
        )
        self.assertEqual(set(currencies), {"CNY"})
        self.assertEqual(currencies["CNY"]["estimated_worst_case"], 70.0)
        self.assertEqual(len(violations), 1)
        self.assertEqual(violations[0]["currency"], "CNY")


if __name__ == "__main__":
    unittest.main()
