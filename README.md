# MOEX ETF Analytics

Portfolio project: dashboard and calculator for comparing Russian mutual funds (БПИФы) against inflation and the MOEX total return index, with a full ELT pipeline behind it.

![Dashboard](docs/dashboard.png)

Pick a fund, a period, and an amount — get nominal return, real return adjusted for CPI, and how it stacks up against the index.

## Architecture

```
MOEX ISS API + CBR SOAP API
        │
        ▼
Airflow (daily)
  ├── ingestion/moex.py             → raw.fund_info, raw.index_prices
  ├── ingestion/fetch_all_prices.py → raw.fund_prices
  └── ingestion/cbr.py              → raw.cbr_macro
        │
        ▼
dbt
  ├── seed     → fund_payout_policy (optional list of funds that pay out income)
  ├── staging  → casting, dedup, bad-price filtering
  └── mart     → fct_market_monthly, fct_fund_monthly_performance
        │
        ▼
PostgreSQL (etf_db)
  ├── FastAPI + Jinja2 → dashboard on :8000
  └── Airflow UI       → 127.0.0.1:8080 (SSH tunnel on the VM)

Docker Compose — all services
Terraform      — VM provisioning (Yandex Cloud)
```

![Airflow DAG](docs/dag.png)

**Schemas.** `raw` holds data as received from the APIs (everything TEXT). Price tables (`fund_prices`, `index_prices`) and the fund registry (`fund_info`) are append-only; `cbr_macro` is a snapshot replaced in one transaction on each load. `analytics` staging casts types, picks one row per key and drops non-positive prices. The mart has two tables: `fct_market_monthly` (benchmark returns, inflation, key rate) and `fct_fund_monthly_performance` (monthly nominal and real return, alpha, trading days, traded value).

## Stack

Python ingestion · Airflow 2.10 · PostgreSQL 15 · dbt Core 1.8 · FastAPI · vanilla JS + Chart.js + Tailwind · Docker Compose · Terraform · GitHub Actions CI/CD

## Data sources

- [MOEX ISS API](https://iss.moex.com/iss/reference/) — fund list and prices, IMOEX (price index, board SNDX) and MCFTR (total return index, board RTSI). Free, no auth.
- [CBR SOAP API](https://www.cbr.ru/secinfo/secinfo.asmx) — monthly inflation (YoY) and key rate, `InflationXML` method.

Funds traded on the boards `TQTF` / `TQIF` until mid-2026 and trade on the main board `TQBR` since then, so one fund's history is spread over several boards. The boards in `MOEX_FUND_BOARDS` (default `TQBR,TQTF,TQIF`, in priority order) are used both to list funds (on `TQBR`, which also lists shares, securities are narrowed to funds by name) and to load prices: for each fund the ingestion asks ISS which of these boards have history and for which dates, then loads each date range from the right board. Prices from other boards (odd-lot, negotiated, foreign-currency) are not used. The same list is the `price_boards` variable in `dbt/dbt_project.yml`; keep the two in sync.

Price loading is incremental in both directions: forward from the latest loaded day, and backward from 2018-01-01 to the earliest loaded day, so missing early history is repaired automatically.

## Methodology

- **Periods are complete calendar months.** The current month is never used. A monthly return is chained to the previous calendar month-end; if the previous month has no trades the return is empty rather than spanning several months.
- **Cumulative return** is the product of monthly returns: `exp(Σ ln(1 + r)) − 1`. Nothing is rounded before compounding.
- **Benchmark** is MCFTR, the MOEX total return index, so it is comparable with funds that reinvest income. IMOEX (price index) is kept as `index_price_return`. `alpha_vs_index` = fund return − MCFTR return.
- **Fund price is treated as total return**, which holds for accumulating funds. Funds that pay out income understate their return. They can be flagged in `dbt/seeds/fund_payout_policy.csv` (`fund_ticker,distributes_income,note`); flagged funds are marked with `*` in the ranking. MOEX ISS has no field for this, so the list is maintained by hand and is empty by default.
- **Real return** uses the Fisher equation, `(1 + nominal) / (1 + inflation) − 1`, over the same months as the nominal figure (only months that have both a return and an inflation value).
- **Inflation.** CBR publishes year-over-year inflation. For a window of exactly 12 consecutive months the cumulative inflation is the YoY value of the last month (exact). For other windows, monthly rates smoothed from YoY, `(1 + yoy)^(1/12) − 1`, are compounded (an approximation); the API reports which one was used in `inflation_is_exact`.
- **Ranking** (`/api/top-funds`) covers the last N months for which inflation is known. A fund is ranked only if it has a return in every month of that window and averages at least 10 trading days per month, so all funds are compared over the same period.
- **Calculator** snaps `from` and `to` to whole months and returns the months actually used (`first_month`, `last_month`, `months_count` vs `months_requested`).
- **Delisted funds** stay in staging with `is_listed = false`; only funds in the latest registry snapshot are loaded each day.

## Project structure

```
moex-fund-compare/
├── ingestion/
│   ├── db.py                 shared connection, raw DDL, insert helpers
│   ├── moex.py
│   ├── cbr.py
│   ├── fetch_all_prices.py
│   └── tests/
├── dbt/
│   ├── models/{staging,mart}/
│   ├── seeds/fund_payout_policy.csv
│   └── tests/
├── airflow/dags/moex_analytics.py
├── api/
│   ├── main.py
│   ├── metrics.py
│   ├── templates/index.html
│   └── tests/
├── infra/
│   ├── bootstrap.sh
│   ├── certs/                Russian Trusted CA certificates
│   ├── install-certs.sh
│   ├── Dockerfile.airflow
│   ├── Dockerfile.api
│   ├── sql/
│   └── terraform/
├── docker-compose.yml
├── requirements-dev.txt
├── ruff.toml
├── .env.example
└── .github/workflows/deploy.yaml
```

## Prerequisite: Russian Trusted CA certificates

MOEX and the Central Bank serve certificates issued by the Ministry of Digital Development, whose root is not in the standard CA bundle. Download the Russian Trusted Root CA and Russian Trusted Sub CA certificates from <https://www.gosuslugi.ru/crt> and put them into `infra/certs/` (`.cer`, `.crt` or `.pem`, DER or PEM; details in `infra/certs/README.md`). The Airflow image build converts and installs them, and fails with a clear message if there are none. Commit them to the repository so the VM build picks them up as well.

## Running locally

```bash
git clone https://github.com/stubchief/moex-fund-compare
cd moex-fund-compare
cp .env.example .env      # set POSTGRES_PASSWORD and AIRFLOW_ADMIN_PASSWORD
docker compose up --build
```

- Dashboard: http://localhost:8000
- Airflow: http://localhost:8080 (user and password from `.env`)

The DAG is unpaused and triggered automatically on `docker compose up`. To trigger it again manually:

```bash
docker compose exec airflow-webserver airflow dags trigger moex_etf_pipeline
```

Variables used by Compose (`.env`):

| Variable | Default | Description |
|---|---|---|
| `POSTGRES_USER` | `airflow` | Postgres user (Airflow metadata and DWH) |
| `POSTGRES_PASSWORD` | required | Postgres password |
| `POSTGRES_DB` | `airflow_db` | Airflow metadata database (the DWH is `etf_db`) |
| `AIRFLOW_ADMIN_USER` | `admin` | Airflow UI admin user |
| `AIRFLOW_ADMIN_PASSWORD` | required | Airflow UI admin password |
| `MOEX_FUND_BOARDS` | `TQBR,TQTF,TQIF` | Boards funds trade on, in priority order |
| `MAX_FAILURE_RATIO` | `0.1` | Share of funds allowed to fail before the price task fails |

Postgres (5432) and the Airflow UI (8080) are published on `127.0.0.1` only.

## Tests

```bash
pip install -r requirements-dev.txt
ruff check .
pytest ingestion/tests api/tests
```

The unit tests use no network and no database. dbt data tests (`dbt test`) run as the last task of the DAG.

## Deployment

Terraform provisions a single VM on Yandex Cloud and via `cloud-init` runs the first deploy.
State is stored remotely in Yandex Object Storage.

### One-time setup

1. Create a Yandex Object Storage bucket for Terraform state (private, versioning enabled).

2. Run bootstrap to create a Terraform service account:
```bash
   bash infra/bootstrap.sh
```

3. Create a static access key for the service account in the Yandex Cloud console
   (IAM → Service accounts → terraform-sa → Static access keys).

4. Add the following secrets to the GitHub repository
   (Settings → Secrets and variables → Actions):

   | Secret | Description |
   |---|---|
   | `YC_KEY_JSON` | Contents of `infra/terraform/key.json` |
   | `YC_FOLDER_ID` | Yandex Cloud folder ID |
   | `SSH_PRIVATE_KEY` | Private SSH key (for VM access; the public key is derived from it) |
   | `AWS_ACCESS_KEY_ID` | Object Storage static key ID (Terraform state) |
   | `AWS_SECRET_ACCESS_KEY` | Object Storage static key secret |
   | `TF_VAR_postgres_password` | PostgreSQL password |
   | `AIRFLOW_ADMIN_PASSWORD` | Airflow UI admin password |

### CI and deploy

The workflow `.github/workflows/deploy.yaml` has two jobs:

- **test** — runs on every push to `main` and on pull requests: `ruff check .` and the unit tests.
- **deploy** — runs only manually (`workflow_dispatch`) after `test` passes: `terraform apply`, waits for the VM, rewrites `/opt/moex-etf/.env` from the secrets, then `git reset --hard origin/main` and `docker compose up --build -d` over SSH.

`vm_external_ip` is printed as a Terraform output and visible in the Actions log.

### Access

- Dashboard: `http://<vm_external_ip>:8000` (public).
- Airflow UI is not exposed by the security group. Open it through an SSH tunnel:
  ```bash
  ssh -L 8080:localhost:8080 ubuntu@<vm_external_ip>   # then http://localhost:8080
  ```
  or list trusted addresses in `airflow_allowed_cidrs` (e.g. `TF_VAR_airflow_allowed_cidrs='["203.0.113.7/32"]'`).
- SSH is open to `ssh_allowed_cidrs` (default `0.0.0.0/0`, key authentication only, so GitHub-hosted runners can deploy).

### Terraform lifecycle

The VM keeps the Postgres volume, so its resource has `prevent_destroy = true`, and changes of the OS image family are ignored (a newer image does not replace the VM). To tear the project down on purpose, remove `prevent_destroy` first.

To provision manually without CI/CD:
```bash
set -a; source .env; set +a
terraform -chdir=infra/terraform init
terraform -chdir=infra/terraform apply
```

## API

| Method | Path | Description |
|---|---|---|
| GET | `/` | Dashboard |
| GET | `/health` | Liveness and database check |
| GET | `/api/funds` | Fund reference list (listed and delisted) |
| GET | `/api/top-funds` | Top N by real return (`?months=12&limit=10`) |
| GET | `/api/performance` | Monthly series for tickers (`?tickers=SBMX,AKGD&from=...&to=...`) |
| GET | `/api/calculator` | Investment calculator (`?ticker=SBMX&amount=100000&from=...&to=...`) |

Dates are `YYYY-MM-DD`; invalid input returns 422/400. Docs at `/docs`.

## Notes on a few choices

- **Postgres, not ClickHouse** — ~100 funds × ~1500 trading days doesn't need a columnar store.
- **Compose, not k8s** — single node, no scaling need.
- **raw stores TEXT** — casting and dedup happen in dbt staging, so raw stays a faithful copy of what the APIs returned.
- **dbt runs from a copy of the project in `/tmp`** — the project directories are mounted read-only into the containers.
