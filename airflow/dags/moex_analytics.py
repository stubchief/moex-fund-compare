"""
airflow/dags/moex_analytics.py

ELT pipeline: CBR macro data + MOEX market data -> raw schema -> dbt models.

Topology:
    ingest_cbr_macro         ─┐
    ingest_moex_index_prices ─┼─> dbt_seed -> dbt_run -> dbt_test
    ingest_moex_fund_list ──> ingest_all_fund_prices ─┘

All ingestion tasks are incremental / idempotent, so a re-run or a skipped day
never needs manual repair. dbt runs from a copy of the project in /tmp, which keeps
the (read-only) project mount clean and avoids file-permission problems.
"""

from datetime import datetime, timedelta

from airflow import DAG
from airflow.operators.bash import BashOperator

default_args = {
    "owner": "airflow",
    "retries": 2,
    "retry_delay": timedelta(minutes=5),
    "execution_timeout": timedelta(hours=2),
}

# Copy the dbt project to a writable location, then run dbt from there.
DBT_PREPARE = (
    "rm -rf /tmp/dbt_run && cp -r /opt/airflow/dbt /tmp/dbt_run && cd /tmp/dbt_run"
)

with DAG(
    dag_id="moex_etf_pipeline",
    default_args=default_args,
    description="End-to-end ELT pipeline for MOEX funds analysis and CBR macro data",
    schedule="@daily",
    start_date=datetime(2026, 1, 1),
    catchup=False,
    max_active_runs=1,
    dagrun_timeout=timedelta(hours=6),
    tags=["moex", "cbr", "dbt"],
) as dag:

    # Monthly inflation (YoY) and key rate from the Central Bank SOAP service.
    ingest_cbr_macro = BashOperator(
        task_id="ingest_cbr_macro",
        bash_command="python /opt/airflow/ingestion/cbr.py macro --from-date 2018-01-01",
    )

    # IMOEX (price index) and MCFTR (total return index), incremental.
    ingest_moex_index_prices = BashOperator(
        task_id="ingest_moex_index_prices",
        bash_command="python /opt/airflow/ingestion/moex.py index-prices",
    )

    # Fund registry snapshot: which funds exist and on which board they trade.
    ingest_moex_fund_list = BashOperator(
        task_id="ingest_moex_fund_list",
        bash_command="python /opt/airflow/ingestion/moex.py fund-list",
    )

    # Daily prices for every fund of the latest registry snapshot, incremental.
    # Fails when too many funds failed (see MAX_FAILURE_RATIO).
    ingest_all_fund_prices = BashOperator(
        task_id="ingest_all_fund_prices",
        bash_command="python /opt/airflow/ingestion/fetch_all_prices.py",
    )

    dbt_seed = BashOperator(
        task_id="dbt_seed",
        bash_command=f"{DBT_PREPARE} && dbt seed --profiles-dir .",
    )

    dbt_run = BashOperator(
        task_id="dbt_run",
        bash_command=f"{DBT_PREPARE} && dbt run --profiles-dir .",
    )

    dbt_test = BashOperator(
        task_id="dbt_test",
        bash_command=f"{DBT_PREPARE} && dbt test --profiles-dir .",
    )

    ingest_moex_fund_list >> ingest_all_fund_prices
    [ingest_cbr_macro, ingest_moex_index_prices, ingest_all_fund_prices] >> dbt_seed
    dbt_seed >> dbt_run >> dbt_test
