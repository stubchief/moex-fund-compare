-- A monthly return of -100% or lower is impossible and signals bad prices.
select fund_ticker, report_month, nominal_return
from {{ ref('fct_fund_monthly_performance') }}
where nominal_return is not null and nominal_return <= -1
