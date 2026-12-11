import copy
import unittest
from datetime import datetime

from floodwatch.core.coverage import nginx_config
from floodwatch.core.labels import label_windows, validate_requests


class ScenarioChecks(unittest.TestCase):
    def setUp(self):
        self.started_at = datetime.fromisoformat("2026-11-21T10:00:00+00:00")
        self.ended_at = datetime.fromisoformat("2026-11-21T10:00:10+00:00")
        self.start = {
            "kind": "request_started", "request_id": "test-random-id",
            "server_id": "first", "client_id": "client-a", "traffic_class": "attack",
            "requested_at": "2026-11-21T10:00:05+00:00",
        }
        self.finish = {
            "kind": "request_finished", "request_id": "test-random-id",
            "server_id": "first", "client_id": "client-a", "traffic_class": "attack",
            "completed_at": "2026-11-21T10:00:05.100000+00:00", "status": 200, "error": None,
        }
        self.access = {
            "server_id": "first", "client_request_id": "test-random-id",
            "client_ip": "172.20.0.5", "status": 200,
        }

    def test_labels_use_actual_sends_and_boundaries(self):
        normal = {**self.start, "traffic_class": "normal", "requested_at": "2026-11-21T10:00:01+00:00"}
        other = {**self.start, "server_id": "second", "requested_at": "2026-11-21T10:00:06+00:00"}
        requests = [normal] * 100 + [self.start, other]
        labels = list(label_windows(requests, ["first", "second"], self.started_at, self.ended_at, "synthetic-test", True))
        self.assertEqual([row["attack"] for row in labels], [0, 0, 1, 1])
        self.assertEqual(labels[0]["normal_sends"], 100)
        self.assertEqual(labels[2]["attack_sends"], 1)
        self.assertTrue(all(row["label_source"] == "client_request_starts" for row in labels))

    def test_unknown_label_coverage_is_explicit(self):
        labels = list(label_windows([self.start], ["first"], self.started_at, self.ended_at, "synthetic-test", False))
        self.assertTrue(all(row["attack"] is None for row in labels))
        self.assertEqual(labels[1]["attack_sends"], 1)

    def test_actual_container_ip_and_requests_match(self):
        requests = validate_requests([self.start, self.finish], [self.access], {"client-a": "172.20.0.5"})
        self.assertEqual(requests, [self.start])

    def test_missing_completion_and_unlogged_send_are_rejected(self):
        for events, access in (([self.start], [self.access]), ([self.start, self.finish], [])):
            with self.subTest(events=events, access=access):
                with self.assertRaises(ValueError):
                    validate_requests(events, access, {"client-a": "172.20.0.5"})

    def test_duplicates_and_wrong_source_ip_are_rejected(self):
        for access in ([self.access, self.access], [{**self.access, "client_ip": "127.0.0.1"}], [{**self.access, "server_id": "second"}]):
            with self.subTest(access=access):
                with self.assertRaises(ValueError):
                    validate_requests([self.start, self.finish], access, {"client-a": "172.20.0.5"})

    def test_bad_http_result_and_bad_finish_time_are_rejected(self):
        for change in ({"status": 503}, {"error": "timeout"}, {"completed_at": "2026-11-21T10:00:04+00:00"}, {"client_id": "wrong"}):
            with self.subTest(change=change):
                with self.assertRaises(ValueError):
                    validate_requests([self.start, {**self.finish, **change}], [self.access], {"client-a": "172.20.0.5"})

    def test_labels_ignore_feature_values_and_schedules(self):
        changed = copy.deepcopy(self.start)
        changed.update({"planned_attack_start": "2026-11-21T10:00:00+00:00", "request_count": 0})
        labels = list(label_windows([changed], ["first"], self.started_at, self.ended_at, "synthetic-test", True))
        self.assertEqual([row["attack"] for row in labels], [0, 1])

    def test_scenario_nginx_config_keeps_random_correlation_id(self):
        config = nginx_config("test-source")
        self.assertIn('"server_id":"test-source"', config)
        self.assertIn('"client_request_id":"$http_x_floodwatch_request_id"', config)
        self.assertIn("access_log off", config)
        self.assertNotIn("traffic_class", config)


if __name__ == "__main__":
    unittest.main()
