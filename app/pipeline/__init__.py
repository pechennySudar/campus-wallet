"""Lifecycle stages: ingest -> replicate (backup + verify) -> recover."""
import logging

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s %(message)s")


class PipelineError(Exception):
    """A stage refused to continue. status_code is the HTTP status the API returns."""

    def __init__(self, status_code: int, detail: str):
        super().__init__(detail)
        self.status_code = status_code
        self.detail = detail
