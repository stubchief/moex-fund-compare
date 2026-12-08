{{ config(materialized='view') }}

with source as (
    select * from {{ source('raw_sources', 'fund_info') }}
),

renamed as (
    select
        upper(trim(secid)) as fund_ticker,
        upper(trim(boardid)) as board_id,
        trim(secname) as fund_name_ru,
        trim(shortname) as fund_short_name,
        trim(isin) as isin,
        nullif(trim(listlevel), '')::integer as list_level,
        ingested_at
    from source
),

deduplicated as (
    select
        *,
        row_number() over (
            partition by fund_ticker
            order by ingested_at desc
        ) as rn,
        max(ingested_at) over () as latest_snapshot_at
    from renamed
)

select
    fund_ticker,
    board_id,
    fund_name_ru,
    fund_short_name,
    isin,
    list_level,
    -- a fund that is absent from the latest registry snapshot is delisted
    (ingested_at = latest_snapshot_at) as is_listed
from deduplicated
where rn = 1
