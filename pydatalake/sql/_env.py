import os


def is_databricks() -> bool:
    """Check if running in a Databricks environment."""
    return "DATABRICKS_RUNTIME_VERSION" in os.environ
