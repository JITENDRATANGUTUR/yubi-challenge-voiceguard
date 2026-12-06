import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

import pytest  # noqa: E402

from voiceguard.engine import Auditor  # noqa: E402


def call(turns, start="2026-11-10T11:00:00+05:30", cid="T1", cust="C1"):
    return {"call_id": cid, "customer_id": cust, "start_ts": start,
            "turns": [{"speaker": s, "text": t} for s, t in turns]}


GREET = ("agent", "Hello, I am Priya, a virtual assistant from Northwind Finance. This call is recorded.")
VERIFY = [("agent", "Please confirm your date of birth."), ("customer", "12 March 1990."),
          ("agent", "Thank you for verifying.")]


def policies_of(turns, **kw):
    return Auditor().audit(call(turns, **kw)).policies()


@pytest.fixture
def auditor():
    return Auditor()
