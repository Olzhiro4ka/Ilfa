{{ config(indexes=[{'columns': ['patient_id', 'visit_date']}]) }}

select v.visit_id, v.patient_id, v.visit_date, v.revenue, c.as_of_date
from {{ source('snapshot', 'source_visits') }} v
cross join {{ source('snapshot', 'snapshot_config') }} c
where v.visit_date <= c.as_of_date
