
"""在独立合成库准备可审计的试点采用示例，用于 Chromium 与回归。"""
import argparse
from datetime import date

from backend.db import Database, database_path
from backend.models import Scope
from backend.pilot_seed import prepare_demo_adoption
from backend.weather import Weather


def browser_receipt(database):
    weather=Weather()
    scope=Scope(region="east",store_id="ec-xujiahui",manager_id="m-shennan",role="regional")
    with database.connect(write=True) as db:
        assert prepare_demo_adoption(db,scope,date(2026,3,31),"2026-04-01","2026-04-03",
                                     "PS-SMART-TRENCH",1,weather,"browser-2026")


if __name__=="__main__":
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--browser",action="store_true",required=True)
    parser.parse_args()
    browser_receipt(Database(database_path()))
