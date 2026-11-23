with totals as (
    select visit_id, sum(amount) as revenue
    from {{ ref('stg_visit_services') }}
    group by visit_id
)
select v.visit_id
from {{ ref('stg_visits') }} v
left join totals t using (visit_id)
where v.revenue <> coalesce(t.revenue, 0)
