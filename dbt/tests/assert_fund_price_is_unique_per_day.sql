-- Fails if staging still has several prices for one fund and day.
select fund_ticker, trade_date, count(*) as row_count
from {{ ref('stg_fund_prices') }}
group by 1, 2
having count(*) > 1
