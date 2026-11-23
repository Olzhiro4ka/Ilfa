select service_name, count(*) as line_count, sum(quantity) as quantity, sum(amount) as revenue
from {{ ref('stg_visit_services') }}
group by service_name
