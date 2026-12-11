import unittest
from datetime import datetime

from floodwatch.core import windows


class WindowHistoryTests(unittest.TestCase):
    def test_idle_windows_and_history(self):
        logs = [
            {"server_id":"lab-nginx-1","event_at":datetime.fromisoformat("2026-11-04T14:21:02+00:00"),"client_ip":"172.17.0.1","method":"GET","path":"/?batch=one&request=0","status":404,"body_bytes":100, "request_time":1.000},
            {"server_id":"lab-nginx-1","event_at":datetime.fromisoformat("2026-11-04T14:21:03+00:00"),"client_ip":"172.17.0.1","method":"GET","path":"/?batch=one&request=1","status":503,"body_bytes":200, "request_time":2.000},
            {"server_id":"lab-nginx-1","event_at":datetime.fromisoformat("2026-11-04T14:21:05+00:00"),"client_ip":"172.17.0.1","method":"GET","path":"/sorting-check-missing?batch=one&request=2","status":200,"body_bytes":300, "request_time":3.000},
            {"server_id":"lab-nginx-2","event_at":datetime.fromisoformat("2026-11-04T14:21:10+00:00"),"client_ip":"172.17.0.1","method":"GET","path":"/?batch=two&request=3","status":200,"body_bytes":100, "request_time":1.000}
        ]

        window_stats = windows.build_window_stats(logs)
        assert window_stats == {
            ("lab-nginx-1", datetime.fromisoformat("2026-11-04T14:21:00+00:00")):
                {
                    "request_count": 2,
                    "count_4xx": 1,
                    "count_5xx": 1,
                    "body_bytes_sum": 300,
                    "request_time_sum": 3.0
                },
            ("lab-nginx-1", datetime.fromisoformat("2026-11-04T14:21:05+00:00")):
                {
                    "request_count": 1,
                    "count_4xx": 0,
                    "count_5xx": 0,
                    "body_bytes_sum": 300,
                    "request_time_sum": 3.0
                },
            ("lab-nginx-2", datetime.fromisoformat("2026-11-04T14:21:10+00:00")):
                {
                    "request_count": 1,
                    "count_4xx": 0,
                    "count_5xx": 0,
                    "body_bytes_sum": 100,
                    "request_time_sum": 1.0
                }
        }

        decision_at = datetime.fromisoformat("2026-11-04T14:21:10+00:00")
        history = windows.build_history(window_stats, "lab-nginx-1", decision_at)
        assert len(history) == 12
        assert history[0] == (datetime.fromisoformat("2026-11-04T14:20:10+00:00"), None)
        assert history[-1] == (
            datetime.fromisoformat("2026-11-04T14:21:05+00:00"),
            window_stats[("lab-nginx-1", datetime.fromisoformat("2026-11-04T14:21:05+00:00"))],
        )
        assert all(start < decision_at for start, _ in history)
        assert sum(stats is None for _, stats in history) == 10

        server_2_history = windows.build_history(
            window_stats, "lab-nginx-2", datetime.fromisoformat("2026-11-04T14:21:15+00:00")
        )
        assert server_2_history[-1][1]["request_count"] == 1
        assert sum(stats is None for _, stats in server_2_history) == 11

        healthy_empty_start = datetime.fromisoformat("2026-11-04T14:20:15+00:00")
        unknown_start = datetime.fromisoformat("2026-11-04T14:20:20+00:00")
        existing_start = datetime.fromisoformat("2026-11-04T14:21:00+00:00")
        filled = windows.fill_idle_windows(
            history, {healthy_empty_start, existing_start}
        )
        assert filled is not history
        assert filled[1] == (healthy_empty_start, {
            "request_count": 0,
            "count_4xx": 0,
            "count_5xx": 0,
            "body_bytes_sum": 0,
            "request_time_sum": 0.0,
        })
        assert filled[2] == (unknown_start, None)
        assert filled[-2] == (existing_start, window_stats[("lab-nginx-1", existing_start)])
        assert history[1] == (healthy_empty_start, None)
