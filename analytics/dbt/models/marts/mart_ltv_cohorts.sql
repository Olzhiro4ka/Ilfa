with mature_patients as (
    select patient_id, first_visit_date, as_of_date,
           date_trunc('month', first_visit_date)::date as cohort_month
    from {{ ref('mart_patient_features') }}
    where (date_trunc('month', first_visit_date) + interval '1 month')::date + 88
          <= as_of_date
),
patient_revenue as (
    select p.patient_id, p.cohort_month, p.as_of_date, sum(v.revenue) as revenue
    from mature_patients p
    join {{ ref('stg_visits') }} v
      on v.patient_id = p.patient_id and v.visit_date < p.first_visit_date + 90
    group by p.patient_id, p.cohort_month, p.as_of_date
)
select cohort_month, as_of_date, 90 as horizon_days, count(*) as cohort_size,
       sum(revenue) as revenue, round(avg(revenue), 2) as revenue_per_patient
from patient_revenue
group by cohort_month, as_of_date
