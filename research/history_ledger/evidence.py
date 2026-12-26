"""Answer as-of questions without data from the simulation."""
from datetime import datetime, UTC
import sqlite3


def sessions(db: sqlite3.Connection, calendar: dict[str, str]):
    """Cross-check every close and the interval between the two feeds."""
    days = sorted(calendar)
    for day in days:
        stamp = datetime.fromisoformat(calendar[day])
        if stamp.tzinfo is None or stamp.astimezone(UTC).date().isoformat() != day:
            raise ValueError("Expected dated exchange close")
    archive = [r[0] for r in db.execute("SELECT day FROM price_session WHERE day>=? ORDER BY day", (days[0],))]
    later = dict(db.execute("SELECT day,close_utc FROM directory_session ORDER BY day"))
    if not archive or not later or days != archive + list(later) or any(calendar[d] != later[d] for d in later):
        raise ValueError("Session coverage or close mismatch")
    prior = datetime.fromisoformat(calendar[archive[-1]])
    for day, created, fresh in db.execute("""
        SELECT day,created_utc,fresh FROM directory_session JOIN directory_snapshot USING(snapshot) ORDER BY day
    """):
        if fresh and datetime.fromisoformat(created) <= prior:
            raise ValueError("Stale directory")
        prior = datetime.fromisoformat(calendar[day])
    db.execute("CREATE TABLE session(day TEXT PRIMARY KEY,close_utc TEXT NOT NULL)")
    db.executemany("INSERT INTO session VALUES (?,?)", calendar.items())
    db.execute("""CREATE VIEW observed_listing AS
        SELECT day,close_utc,snapshot,ticker,name,venue,traded,etf,test,status
        FROM directory_session JOIN listing USING(snapshot) WHERE fresh=1""")
    db.execute("""CREATE VIEW issuer_capture AS
        SELECT day,(SELECT max(captured_utc) FROM sec_capture WHERE captured_utc<=close_utc) AS captured_utc
        FROM directory_session""")


def lookup(db: sqlite3.Connection, day: str, ticker: str, security_id: str | None = None) -> dict:
    """Return attributed observations. Do not infer any issuer match from a ticker."""
    close, = db.execute("SELECT close_utc FROM session WHERE day=?", (day,)).fetchone() or (None,)
    if close is None:
        raise KeyError(day)
    listing = db.execute("SELECT snapshot,name,venue,traded,etf,test,status FROM observed_listing "
                         "WHERE day=? AND ticker=?", (day, ticker)).fetchone()
    sec = db.execute("""SELECT captured_utc,cik,name,venue FROM issuer_capture JOIN sec_identity USING(captured_utc)
                     WHERE day=? AND ticker=? ORDER BY cik""", (day, ticker.replace(".", "-"))).fetchall()
    classes = db.execute("""SELECT first,classification FROM archive_class
        WHERE security_id=? AND ticker=? AND ? BETWEEN first AND last""", (security_id, ticker, day)).fetchall()
    filings = {}
    for _, cik, _, _ in sec:
        filings[cik] = db.execute("""SELECT accession,form,accepted_utc FROM filing
              WHERE cik=? AND accepted_utc<=? AND filed<=? ORDER BY accepted_utc DESC,accession LIMIT 1""",
                                  (cik, close, day)).fetchone()
    return dict(day=day, ticker=ticker, close_utc=close, fresh_listing=listing,
                sec_matches=sec, latest_indexed_filing=filings, archive_intervals=classes,
                provider_eligibility="UNVERIFIED")


def audit(db: sqlite3.Connection, review: sqlite3.Connection) -> dict:
    """Examine every flagged symbol at every post-archive close, including gaps."""
    review.execute("""CREATE TABLE investigation(
        ticker TEXT REFERENCES candidate(ticker), day TEXT, fresh_listing INTEGER,
        sec_count INTEGER, unique_cik TEXT, prior_relation TEXT, latest_filing TEXT,
        provider_eligibility TEXT CHECK(provider_eligibility='UNVERIFIED'), PRIMARY KEY(ticker,day))""")
    days = [day for day, in db.execute("SELECT day FROM directory_session ORDER BY day")]
    for ticker, sid, issuer in review.execute("SELECT ticker,security_id,prior_issuer FROM candidate"):
        for day in days:
            obs = lookup(db, day, ticker, sid)
            matches = obs["sec_matches"]
            cik = matches[0][1] if len(matches) == 1 else None
            relation = "unknown"
            if cik and issuer and issuer.startswith("SEC_CIK:"):
                relation = "agrees" if issuer == "SEC_CIK:" + cik else "conflict"
            filing = obs["latest_indexed_filing"].get(cik)
            review.execute("INSERT INTO investigation VALUES (?,?,?,?,?,?,?,?)",
                           (ticker, day, int(bool(obs["fresh_listing"])), len(matches), cik,
                            relation, filing[0] if filing else None, obs["provider_eligibility"]))
    return {
        "stale": [r[0] for r in db.execute("SELECT day FROM directory_session WHERE fresh=0 ORDER BY day")],
        "issuer_conflicts": [r[0] for r in review.execute(
            "SELECT DISTINCT ticker FROM investigation WHERE prior_relation='conflict' ORDER BY ticker")],
        "target_differences": list(review.execute("""
            SELECT s.scenario,count(*),min(s.day),max(s.day) FROM simulation s JOIN simulation b USING(day)
            WHERE b.scenario='base' AND CAST(s.target AS REAL)<>CAST(b.target AS REAL) GROUP BY s.scenario""")),
    }
