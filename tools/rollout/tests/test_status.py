import copy
import importlib.util
from pathlib import Path
import unittest

spec = importlib.util.spec_from_file_location('status', Path(__file__).parents[1] / 'status.py')
status = importlib.util.module_from_spec(spec)
spec.loader.exec_module(status)

class StatusTest(unittest.TestCase):
    def setUp(self):
        self.deployment = {'metadata': {'generation': 4}, 'spec': {'replicas': 3}, 'status': {
            'observedGeneration': 4, 'replicas': 3, 'updatedReplicas': 3,
            'readyReplicas': 3, 'availableReplicas': 3}}
        self.application = {'status': {'sync': {'status': 'Synced'}, 'health': {'status': 'Healthy'}}}
        self.slices = {'items': [{'endpoints': [{'addresses': ['10.0.0.' + str(i)],
            'conditions': {'ready': True}} for i in range(3)]}]}

    def check(self):
        return status.assess(self.deployment, self.application, self.slices)

    def test_healthy(self):
        self.assertEqual(self.check(), [])

    def test_incomplete_rollout_and_stale_status(self):
        for key in ('observedGeneration', 'replicas', 'updatedReplicas', 'readyReplicas', 'availableReplicas'):
            with self.subTest(key=key):
                d = copy.deepcopy(self.deployment)
                d['status'][key] -= 1
                self.assertTrue(status.assess(d, self.application, self.slices))

    def test_deadline_exceeded_even_when_counts_match(self):
        self.deployment['status']['conditions'] = [
            {'type': 'Progressing', 'status': 'False', 'reason': 'ProgressDeadlineExceeded'}]
        self.assertTrue(self.check())

    def test_argo_not_synced_or_healthy(self):
        for key in ('sync', 'health'):
            app = copy.deepcopy(self.application)
            app['status'][key]['status'] = 'Unknown'
            self.assertTrue(status.assess(self.deployment, app, self.slices))

    def test_only_unique_explicitly_ready_nonterminating_addresses_count(self):
        self.slices['items'] *= 2
        self.assertEqual(self.check(), [])
        self.slices['items'][0]['endpoints'][0]['conditions']['terminating'] = True
        self.assertTrue(self.check())

    def test_unknown_endpoint_readiness_is_failure(self):
        self.slices['items'][0]['endpoints'][0]['conditions'] = {}
        self.assertTrue(self.check())

    def test_missing_state_and_scaled_to_zero_fail(self):
        self.assertTrue(status.assess({}, {}, {}))
        self.deployment['spec']['replicas'] = 0
        self.assertTrue(self.check())

if __name__ == '__main__':
    unittest.main()
