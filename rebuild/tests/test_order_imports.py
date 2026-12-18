from pathlib import Path
import subprocess
import sys


def test_basic_orders_are_independent_of_feed_and_reconciliation():
    subprocess.run([sys.executable, "-B", "-c", """
import sys
from stocker_batch import paper_buy, paper_sell
assert not {"stocker_batch.v3_broker", "stocker_batch.v3_feed"} & sys.modules.keys()
"""], cwd=Path(__file__).resolve().parents[1], check=True)
