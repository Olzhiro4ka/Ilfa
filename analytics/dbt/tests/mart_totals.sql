with source_totals as (
    select count(*) as visit_count, coalesce(sum(revenue), 0) as revenue
    from {{ ref('stg_visits') }}
)
select *
from source_totals
where visit_count <> (select coalesce(sum(frequency), 0) from {{ ref('mart_patient_features') }})
   or visit_count <> (select coalesce(sum(visit_count), 0) from {{ ref('mart_visits_daily') }})
   or revenue <> (select coalesce(sum(monetary), 0) from {{ ref('mart_patient_features') }})
   or revenue <> (select coalesce(sum(revenue), 0) from {{ ref('mart_visits_daily') }})
   or revenue <> (select coalesce(sum(revenue), 0) from {{ ref('mart_service_revenue') }})
