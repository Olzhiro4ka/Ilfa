{{ config(indexes=[{'columns': ['patient_id', 'segment_id']}, {'columns': ['segment_id', 'patient_id']}]) }}

select f.patient_id, f.as_of_date, s.segment_id, s.reason_code
from {{ ref('mart_patient_features') }} f
cross join lateral (values
    ('new', 'FIRST_VISIT_WITHIN_30_DAYS', f.as_of_date - f.first_visit_date < 30),
    ('repeat_high_revenue', 'REPEAT_AND_REVENUE_AT_LEAST_20000',
        f.frequency >= 2 and f.monetary >= 20000),
    ('one_time', 'EXACTLY_ONE_VISIT', f.frequency = 1),
    ('long_absent', 'NO_VISIT_FOR_180_DAYS', f.recency_days >= 180)
) s(segment_id, reason_code, matches)
where s.matches
