{{ config(materialized='view') }}

with source as (
    select * from {{ source('raw_sources', 'index_prices') }}
    where close is not null
),

renamed as (
    select
        upper(trim(secid)) as index_ticker,
        cast(tradedate as date) as trade_date,
        cast(close as numeric(14, 4)) as close_price,
        cast(value as numeric(18, 2)) as volume_rub,
        ingested_at
    from source
),

valid as (
    select * from renamed where close_price > 0
),

deduplicated as (
    select
        *,
        row_number() over (
            partition by index_ticker, trade_date
            order by ingested_at desc
        ) as rn
    from valid
)

select
    index_ticker,
    trade_date,
    close_price,
    volume_rub
from deduplicated
where rn = 1
