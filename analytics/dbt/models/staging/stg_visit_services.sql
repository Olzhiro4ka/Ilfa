select s.visit_id, s.line_number, s.service_name, s.quantity, s.amount,
       v.patient_id, v.visit_date
from {{ source('snapshot', 'source_visit_services') }} s
join {{ ref('stg_visits') }} v using (visit_id)
