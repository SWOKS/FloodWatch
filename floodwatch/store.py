"""PostgreSQL storage for issued window decisions."""

from getpass import getuser

import psycopg
from psycopg.rows import dict_row
from psycopg.types.json import Jsonb

from .replay import PROJECT_DIR, RULE_VERSION


CREATE_RESULTS = """
CREATE TABLE IF NOT EXISTS window_results (
    run_id text NOT NULL,
    server_id text NOT NULL,
    window_start timestamptz NOT NULL,
    window_end timestamptz NOT NULL,
    decision_at timestamptz NOT NULL,
    rule_version text NOT NULL,
    threshold bigint NOT NULL CHECK (threshold > 0),
    request_count bigint CHECK (request_count >= 0),
    coverage text NOT NULL CHECK (coverage IN ('complete', 'partial', 'unknown')),
    decision text NOT NULL CHECK (decision IN ('alert', 'normal', 'unavailable')),
    PRIMARY KEY (run_id, server_id, window_start, rule_version, threshold)
)
"""

CREATE_ANALYTICS = """
CREATE TABLE IF NOT EXISTS analytics_results (
    run_id text NOT NULL,
    server_id text NOT NULL,
    window_start timestamptz NOT NULL,
    decision_at timestamptz NOT NULL,
    model_version text NOT NULL,
    assessment jsonb NOT NULL,
    PRIMARY KEY (run_id, server_id, window_start, model_version)
)
"""

INSERT_ANALYTICS = """
INSERT INTO analytics_results (
    run_id, server_id, window_start, decision_at, model_version, assessment
) VALUES (%s, %s, %s, %s, %s, %s)
ON CONFLICT (run_id, server_id, window_start, model_version) DO NOTHING
"""

INSERT_RESULT = """
INSERT INTO window_results (
    run_id, server_id, window_start, window_end, decision_at, rule_version,
    threshold, request_count, coverage, decision, alert_model_version
) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
ON CONFLICT (run_id, server_id, window_start, rule_version, threshold) DO NOTHING
"""


def connect():
    return psycopg.connect(
        host=str(PROJECT_DIR / ".demo-state" / "socket"),
        port=55432,
        dbname="postgres",
        user=getuser(),
        connect_timeout=3,
        options="-c timezone=UTC",
        row_factory=dict_row,
    )


def initialize():
    with connect() as connection:
        connection.execute(CREATE_RESULTS)
        connection.execute("ALTER TABLE window_results ADD COLUMN IF NOT EXISTS alert_model_version text")
        connection.execute(CREATE_ANALYTICS)


def check_connection():
    with connect() as connection:
        connection.execute("SELECT 1 FROM window_results LIMIT 1")


def alert_model_version(source):
    assessment = source.get("analytics")
    if assessment and assessment.get("detector_mode") == "alerts" and assessment["decision"] != "unavailable":
        return assessment["model_version"]
    return None


def save_step(run_id, step, threshold):
    rows = [
        (
            run_id, source["server_id"], step["window_start"], step["window_end"],
            step["decision_at"], RULE_VERSION, threshold, source["request_count"],
            source["coverage"], source["decision"], alert_model_version(source),
        )
        for source in step["sources"]
    ]
    analytical_rows = [
        (run_id, source["server_id"], step["window_start"], step["decision_at"],
         source["analytics"]["model_version"], Jsonb(source["analytics"]))
        for source in step["sources"] if "analytics" in source
    ]
    with connect() as connection, connection.cursor() as cursor:
        cursor.executemany(INSERT_RESULT, rows)
        if analytical_rows:
            cursor.executemany(INSERT_ANALYTICS, analytical_rows)


def list_alerts(run_id):
    with connect() as connection:
        return connection.execute(
            """
            SELECT server_id, window_start, window_end, decision_at, rule_version,
                   threshold, request_count
            FROM window_results
            WHERE run_id = %s AND decision = 'alert' AND alert_model_version IS NULL
            ORDER BY decision_at DESC, server_id, rule_version, threshold
            """,
            (run_id,),
        ).fetchall()


def list_analytics_alerts(run_id, version):
    with connect() as connection:
        return connection.execute(
            """
            SELECT a.server_id, a.window_start, a.decision_at, a.model_version, a.assessment
            FROM analytics_results AS a
            WHERE a.run_id = %s AND a.model_version = %s AND a.assessment->>'decision' = 'alert'
                AND (NOT (a.assessment ? 'detector_mode') OR EXISTS (
                    SELECT 1 FROM window_results AS w
                    WHERE (w.run_id, w.server_id, w.window_start) = (a.run_id, a.server_id, a.window_start)
                        AND w.alert_model_version = a.model_version
                ))
            ORDER BY a.decision_at DESC, a.server_id
            """,
            (run_id, version),
        ).fetchall()
