select m.patient_id, m.segment_id
from {{ ref('mart_segment_memberships') }} m
left join {{ ref('mart_patient_features') }} f using (patient_id, as_of_date)
group by m.patient_id, m.segment_id
having count(*) <> 1 or count(f.patient_id) <> 1 or count(m.reason_code) <> 1
