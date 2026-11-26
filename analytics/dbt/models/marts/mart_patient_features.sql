{{ config(indexes=[{'columns': ['patient_id']}, {'columns': ['last_visit_date', 'patient_id']}]) }}

with rfm as (
    select v.patient_id, p.surname, p.given_name, v.as_of_date,
           min(v.visit_date) as first_visit_date,
           max(v.visit_date) as last_visit_date,
           v.as_of_date - max(v.visit_date) as recency_days,
           count(*) as frequency,
           sum(v.revenue) as monetary,
           count(*) filter (where not v.revenue_known) as unknown_revenue_visits
    from {{ ref('stg_visits') }} v
    join {{ ref('stg_patients') }} p using (patient_id)
    group by v.patient_id, p.surname, p.given_name, v.as_of_date
),
stage_dates as (
    select s.patient_id, d.start_service,
           max(s.visit_date) filter (where s.service_name = d.start_service) as started,
           max(s.visit_date) filter (where s.service_name = d.end_service) as ended
    from {{ ref('stg_visit_services') }} s
    join {{ source('snapshot', 'source_service_stages') }} d
      on s.service_name in (d.start_service, d.end_service)
    group by s.patient_id, d.start_service, d.end_service
),
stage_flags as (
    select patient_id, bool_or(started is not null and (ended is null or ended < started))
           as possible_unfinished_stage
    from stage_dates
    group by patient_id
)
select rfm.*,
       case when exists (select 1 from {{ source('snapshot', 'source_service_stages') }})
            then coalesce(f.possible_unfinished_stage, false) end as possible_unfinished_stage
from rfm
left join stage_flags f using (patient_id)
