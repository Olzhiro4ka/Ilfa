select *
from {{ ref('mart_ltv_cohorts') }}
where (cohort_month + interval '1 month')::date + horizon_days - 2 > as_of_date
   or cohort_size <= 0 or revenue_per_patient <> round(revenue / cohort_size, 2)
