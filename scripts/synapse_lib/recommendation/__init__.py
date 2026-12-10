"""Data-driven solution recommendation (config/solution_recommendation_policy.json)."""

from scripts.synapse_lib.recommendation.advisor import LADDER, recommend  # noqa: F401
from scripts.synapse_lib.recommendation.signals import RecommendationError, latest_report, load_policy, report_signals, table_signals  # noqa: F401
