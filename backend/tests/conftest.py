import os
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
os.environ.pop("TRIPS_TABLE", None)
os.environ.pop("ALERTS_TOPIC_ARN", None)
os.environ["FOGGUARD_LLM"] = "off"
