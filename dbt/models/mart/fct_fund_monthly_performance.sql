{{ config(materialized='table') }}

-- One row per fund per COMPLETE calendar month.
-- Returns are NOT rounded here: rounding before compounding accumulates error.

with fund_prices as (
    select *
    from {{ ref('stg_fund_prices') }}
    where trade_date < date_trunc('month', current_date)
),

-- 1. Month-end close, trading days and traded value per fund and month.
monthly as (
    select
        fund_ticker,
        date_trunc('month', trade_date)::date as report_month,
        (array_agg(close_price order by trade_date desc))[1] as month_end_price,
        count(*) as trading_days,
        sum(volume_rub) as total_monthly_volume_rub
    from fund_prices
    group by 1, 2
),

-- 2. Chain to the PREVIOUS calendar month-end so monthly returns compound to the true
--    cumulative return. If the previous month has no trades the return is NULL
--    instead of silently spanning several months.
chained as (
    select
        *,
        lag(report_month) over w as prev_month,
        lag(month_end_price) over w as prev_price
    from monthly
    window w as (partition by fund_ticker order by report_month)
),

fund_returns as (
    select
        fund_ticker,
        report_month,
        trading_days,
        total_monthly_volume_rub,
        case
            when prev_month = (report_month - interval '1 month')::date and prev_price > 0
                then (month_end_price / prev_price - 1)::double precision
        end as nominal_return
    from chained
),

market as (
    select * from {{ ref('fct_market_monthly') }}
),

payout_policy as (
    select upper(trim(fund_ticker)) as fund_ticker, bool_or(distributes_income) as distributes_income
    from {{ ref('fund_payout_policy') }}
    group by 1
)

select
    r.fund_ticker,
    r.report_month,
    r.nominal_return,
    m.index_return,
    m.index_price_return,
    m.monthly_inflation,
    m.yoy_inflation,
    -- Fisher equation: (1 + nominal) / (1 + inflation) - 1
    case
        when r.nominal_return is not null and m.monthly_inflation is not null
            then (1 + r.nominal_return) / (1 + m.monthly_inflation) - 1
    end as real_return,
    -- alpha against the TOTAL return index
    case
        when r.nominal_return is not null and m.index_return is not null
            then r.nominal_return - m.index_return
    end as alpha_vs_index,
    m.key_rate,
    r.trading_days,
    r.total_monthly_volume_rub,
    coalesce(p.distributes_income, false) as distributes_income
from fund_returns r
left join market m on r.report_month = m.report_month
left join payout_policy p on r.fund_ticker = p.fund_ticker
