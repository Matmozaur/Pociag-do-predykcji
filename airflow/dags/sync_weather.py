"""DAG sync_weather — every 6 hours: daily weather for Poland, recent past and forecast."""

from __future__ import annotations

from datetime import timedelta

import pendulum
from airflow.decorators import dag, task

WARSAW = pendulum.timezone("Europe/Warsaw")


@dag(
    dag_id="sync_weather",
    schedule="15 */6 * * *",
    start_date=pendulum.datetime(2026, 1, 1, tz=WARSAW),
    catchup=False,
    max_active_runs=1,
    default_args={"retries": 2, "retry_delay": timedelta(minutes=10)},
    tags=["pociag"],
)
def sync_weather() -> None:
    @task
    def weather() -> dict[str, int]:
        from pociag_processing.pipelines import sync_weather as run

        return run(pendulum.now(WARSAW).date())

    weather()


sync_weather()
