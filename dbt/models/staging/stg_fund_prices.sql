{{ config(materialized='view') }}

with source as (
    select * from {{ source('raw_sources', 'fund_prices') }}
    where close is not null
),

renamed as (
    select
        upper(trim(secid)) as fund_ticker,
        upper(trim(boardid)) as board_id,
        cast(tradedate as date) as trade_date,
        cast(close as numeric(12, 4)) as close_price,
        cast(value as numeric(16, 2)) as volume_rub,
        cast(numtrades as integer) as num_trades,
        ingested_at
    from source
),

valid as (
    -- only the main trading boards (not odd-lot, negotiated or foreign-currency boards);
    -- a zero / negative close is bad data and would break return calculations
    select *
    from renamed
    where close_price > 0
      and board_id in ({% for b in var('price_boards') %}'{{ b }}'{% if not loop.last %}, {% endif %}{% endfor %})
),

deduplicated as (
    select
        *,
        row_number() over (
            partition by fund_ticker, trade_date
            -- deterministic: board priority (TQBR first), then latest load, then liquidity
            order by
                case board_id
                    {% for b in var('price_boards') %}when '{{ b }}' then {{ loop.index }} {% endfor %}
                    else 99
                end,
                ingested_at desc,
                volume_rub desc nulls last
        ) as rn
    from valid
)

select
    fund_ticker,
    trade_date,
    close_price,
    volume_rub,
    num_trades
from deduplicated
where rn = 1
