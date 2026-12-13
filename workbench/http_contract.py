"""Shared route segment bounds for the REST server and Python client."""
import re


PROJECT_SEGMENT = r"[A-Za-z][A-Za-z0-9_.-]{0,95}"
OPERATION_SEGMENT = r"[a-z][a-z0-9._]{0,95}"
PROJECT_ID_PATTERN = re.compile(PROJECT_SEGMENT + r"\Z")
OPERATION_ID_PATTERN = re.compile(OPERATION_SEGMENT + r"\Z")
ROUTE_PATTERN = re.compile(
    r"/v1/projects/(?P<project>" + PROJECT_SEGMENT + r")/operations/(?P<operation>" + OPERATION_SEGMENT + r")\Z"
)
