"""Entry point for the Claude skill: python scripts/run.py <command> ..."""
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from nse_options_agent.cli import main  # noqa: E402

sys.exit(main())
