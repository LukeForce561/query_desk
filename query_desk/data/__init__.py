"""Sample data and smart suggestion helpers."""
from query_desk.data.samples import DATASETS, get_sample, load_all_into, safe_table_name
from query_desk.data.suggestions import suggest_followups, explain_error, has_pii

__all__ = [
    "DATASETS",
    "get_sample",
    "load_all_into",
    "safe_table_name",
    "suggest_followups",
    "explain_error",
    "has_pii",
]
