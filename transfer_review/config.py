"""Settings. Everything a deployer may want to change is here or in settings.env."""
from __future__ import annotations

import os
from pathlib import Path

PRODUCT_NAME = os.environ.get("RTR_PRODUCT_NAME", "Redwood Data Transfer Review")
ROOT = Path(__file__).resolve().parent.parent
DATA = Path(os.environ.get("RTR_DATA", ROOT / "data"))

# The company's documents: a clone of the public EnterpriseRAG-Bench repository.
COMPANY_ROOT = Path(os.environ.get("RTR_COMPANY_DOCS", ROOT.parent / "EnterpriseRAG-Bench")) / "generated_data" / "sources"
# Citations link to this exact published version, so a link never drifts from the quote.
COMPANY_COMMIT = "d36685e273713975ee20299bbf1ab64165575b3c"
COMPANY_URL = "https://github.com/onyx-dot-app/EnterpriseRAG-Bench/blob/" + COMPANY_COMMIT + "/generated_data/sources/"

COMPANY_INDEX = DATA / "company.sqlite"
RULES_DIR = Path(os.environ.get("RTR_RULES", ROOT / "rules"))
FLAWS_CSV = DATA / "known_exploited_vulnerabilities.csv"
TRAFFIC_CSV = DATA / "ai_traffic_by_hour.csv"
RECORDS = DATA / "records.sqlite"

MAX_STEP_TOKENS = 32_000      # one investigation step must fit a 32k-token local model
MAX_STEPS = 14                # model turns per request
MAX_COST_USD = float(os.environ.get("RTR_MAX_COST", "0.60"))   # per request
REQUESTS = ROOT / "requests"
