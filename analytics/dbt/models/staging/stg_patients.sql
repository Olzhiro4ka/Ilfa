select patient_id, surname, given_name
from {{ source('snapshot', 'source_patients') }}
