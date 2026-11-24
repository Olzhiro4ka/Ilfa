select visit_date, count(*) as visit_count, count(distinct patient_id) as patient_count,
       sum(revenue) as revenue
from {{ ref('stg_visits') }}
group by visit_date
