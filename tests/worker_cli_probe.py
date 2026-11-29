"""Run the public worker module with --once under the same no-network guard."""

import os
import runpy
import sys

import pytest

from tests.pg_safety import protect_postgres
from tests.support import no_network

with pytest.MonkeyPatch.context() as patch:
    protect_postgres(patch, os.environ["PGDATABASE"])
    no_network(patch)
    sys.argv = ["pipelines.workspace_worker", "--once"]
    runpy.run_module("pipelines.workspace_worker", run_name="__main__")
