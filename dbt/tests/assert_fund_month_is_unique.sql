-- Fails if a fund has more than one row for a month.
select fund_ticker, report_month, count(*) as row_count
from {{ ref('fct_fund_monthly_performance') }}
group by 1, 2
having count(*) > 1
