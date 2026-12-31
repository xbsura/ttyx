"""Private hosted-relay counters. The CLI entry point returns aggregates only."""
import argparse
from contextlib import closing
import datetime
import json
import os
from pathlib import Path
import sqlite3
import time

EVENTS = ("visit", "demo", "copy", "install")
SOURCES = ("direct", "github", "v2ex", "x", "reddit", "linuxdo", "video", "bluesky", "other")
DAYS = 90


class Metrics:
    def __init__(self, access):
        self.scope = access.scope
        self.path = access.db.with_name("metrics.sqlite")
        self.last_cleanup = None
        with closing(self.connect()) as db:
            os.chmod(self.path, 0o600)
            db.executescript("""
                CREATE TABLE IF NOT EXISTS counters(
                  day INTEGER, event TEXT, source TEXT, n INTEGER,
                  PRIMARY KEY(day,event,source));
                CREATE TABLE IF NOT EXISTS activity(
                  day INTEGER, installation TEXT, kind TEXT,
                  PRIMARY KEY(day,installation,kind));
                CREATE TABLE IF NOT EXISTS excluded(installation TEXT PRIMARY KEY);
            """)

    def connect(self):
        return sqlite3.connect(self.path, timeout=.15)

    def prune(self, db, today):
        if today != self.last_cleanup:
            for table in ("counters", "activity"):
                db.execute(f"DELETE FROM {table} WHERE day<=?", (today-DAYS,))
            self.last_cleanup = today

    def event(self, data):
        if not isinstance(data, dict) or set(data) != {"event", "source"}:
            return
        event, source = data["event"], data["source"]
        if event not in EVENTS or source not in SOURCES:
            return
        today = int(time.time()) // 86400
        with closing(self.connect()) as db, db:
            self.prune(db, today)
            db.execute("INSERT INTO counters VALUES(?,?,?,1) ON CONFLICT(day,event,source) "
                       "DO UPDATE SET n=n+1", (today, event, source))

    def preference(self, owner, enabled):
        tag = self.scope("metrics", owner)
        with closing(self.connect()) as db, db:
            if enabled:
                db.execute("DELETE FROM excluded WHERE installation=?", (tag,))
            else:
                db.execute("INSERT OR IGNORE INTO excluded VALUES(?)", (tag,))
                db.execute("DELETE FROM activity WHERE installation=?", (tag,))

    def record(self, owner, kind):
        if kind not in ("registered", "connected", "phone"):
            return
        today = int(time.time()) // 86400
        tag = self.scope("metrics", owner)
        try:
            with closing(self.connect()) as db, db:
                self.prune(db, today)
                db.execute("INSERT OR IGNORE INTO activity SELECT ?,?,? WHERE NOT EXISTS "
                           "(SELECT 1 FROM excluded WHERE installation=?)", (today, tag, kind, tag))
        except sqlite3.Error:
            # Serving a terminal must never depend on the metrics database.
            pass


def report(folder, days=7):
    """Count each relay installation once, independent of tabs, refreshes or link count."""
    end = int(time.time()) // 86400
    start = end - days + 1
    uri = (Path(folder)/"metrics.sqlite").resolve().as_uri() + "?mode=ro"
    with closing(sqlite3.connect(uri, uri=True)) as db:
        totals = {}
        for event, source, n in db.execute("SELECT event,source,sum(n) FROM counters "
                                          "WHERE day BETWEEN ? AND ? GROUP BY event,source", (start,end)):
            totals.setdefault(source, {})[event] = n
        sessions = {}
        active = {kind:set() for kind in ("connected","registered","phone")}
        for day, tag, kind in db.execute("SELECT day,installation,kind FROM activity WHERE day>? AND day<=?",
                                          (end-DAYS,end)):
            if day >= start:
                active[kind].add(tag)
            if kind == "connected":
                sessions.setdefault(tag,set()).add(day)
    retention = {}
    for delta in (1,7):
        # Only complete UTC days qualify for retention.
        eligible = [hits for hits in sessions.values() if min(hits)+delta < end]
        retention[f"D{delta}"] = dict(eligible=len(eligible), returned=sum(min(x)+delta in x for x in eligible))
    # Read only a single aggregate from the live entitlement ledger. Do not
    # join billing records to terminal use, site visits or installation tags.
    billing = Path(folder)/"billing-live.sqlite"
    paid = None
    if billing.is_file():
        with closing(sqlite3.connect(billing.resolve().as_uri()+"?mode=ro", uri=True)) as db:
            paid = db.execute("SELECT count(*) FROM accounts WHERE paid_until>? AND price IS NOT NULL",
                              (int(time.time()),)).fetchone()[0]
    return dict(unexpired_live_entitlements=paid, as_of_utc=str(datetime.datetime.now(datetime.timezone.utc).date()),
                period_days=days, public_events=totals, unique_installations={k:len(v) for k,v in active.items()},
                first_connections=sum(min(x)>=start for x in sessions.values()),
                connected_90d=len(sessions), repeat_days_90d=sum(len(x)>1 for x in sessions.values()),
                retention_90d=retention)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="Local aggregate report. No viewer or account data is shown.")
    parser.add_argument("--data-dir", required=True)
    parser.add_argument("--days", type=int, choices=range(1,DAYS+1), default=7, metavar="1–90")
    args = parser.parse_args()
    print(json.dumps(report(args.data_dir, args.days), indent=2, sort_keys=True))
