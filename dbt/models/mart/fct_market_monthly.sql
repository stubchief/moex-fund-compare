{{ config(materialized='table') }}

-- One row per COMPLETE calendar month: benchmark returns, inflation, key rate.
-- The current (unfinished) month is excluded.

with index_month_end as (
    select
        index_ticker,
        date_trunc('month', trade_date)::date as report_month,
        (array_agg(close_price order by trade_date desc))[1] as month_end_value
    from {{ ref('stg_index_prices') }}
    where trade_date < date_trunc('month', current_date)
    group by 1, 2
),

chained as (
    select
        *,
        lag(report_month) over w as prev_month,
        lag(month_end_value) over w as prev_value
    from index_month_end
    window w as (partition by index_ticker order by report_month)
),

index_returns as (
    select
        index_ticker,
        report_month,
        -- chained to the PREVIOUS calendar month-end; a gap gives NULL, not a multi-month return
        case
            when prev_month = (report_month - interval '1 month')::date and prev_value > 0
                then (month_end_value / prev_value - 1)::double precision
        end as ret
    from chained
),

pivoted as (
    select
        report_month,
        -- MCFTR is the total return index: the right benchmark for funds that reinvest income
        max(ret) filter (where index_ticker = 'MCFTR') as index_return,
        max(ret) filter (where index_ticker = 'IMOEX') as index_price_return
    from index_returns
    group by 1
),

macro as (
    select * from {{ ref('stg_cbr_macro') }}
)

select
    p.report_month,
    p.index_return,
    p.index_price_return,
    -- YoY inflation as a fraction (0.0744 = 7.44%)
    (m.inflation_rate / 100.0)::double precision as yoy_inflation,
    -- Smoothed monthly rate derived from YoY: (1 + yoy)^(1/12) - 1.
    -- An approximation of that month's inflation; exact only over a 12-month window.
    (power(1 + m.inflation_rate / 100.0, 1.0 / 12) - 1)::double precision as monthly_inflation,
    m.key_rate
from pivoted p
left join macro m on p.report_month = m.report_month
