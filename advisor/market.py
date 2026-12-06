"""Is the Indian stock market trading today? Used so no morning message is sent on weekends or NSE holidays.

Weekends are decided from the calendar. Holidays are decided from live data: once the market has
opened (09:15 IST) Yahoo shows an intraday Nifty bar dated today, and on a holiday it does not.
That avoids a hard-coded holiday list that would silently go out of date. If the check itself fails
(no internet, Yahoo down) we assume the market IS open, so a real trading day is never skipped.

Catch-up runs: Windows runs a missed task as soon as the PC starts (StartWhenAvailable). Before 09:00 IST that
run is skipped (the 09:20 trigger sends the message); between 09:00 and the open it waits for the open so the
holiday check can be made.
"""
from __future__ import annotations
import time
from datetime import date, datetime, time as dtime, timedelta, timezone

IST = timezone(timedelta(hours=5, minutes=30))  # India has no daylight saving
TOO_EARLY = dtime(9, 0)      # before this a weekday run is a catch-up; the 09:20 trigger will do the real one
OPEN_AT = dtime(9, 16)       # first minutes after the 09:15 opening bell
CLOSE_SETTLED = dtime(15, 45)  # the day's bar is final shortly after the 15:30 close
NIFTY = "^NSEI"


def now_ist() -> datetime:
    return datetime.now(IST)


def last_completed_session(now: datetime | None = None) -> date:
    """Date of the newest FULLY completed trading day (weekday calendar only; holidays are not known here)."""
    now = now or now_ist()
    d = now.date()
    if not (now.weekday() < 5 and now.time() >= CLOSE_SETTLED):
        d -= timedelta(days=1)
    while d.weekday() >= 5:
        d -= timedelta(days=1)
    return d


def _nifty_traded_on(day: date) -> bool | None:
    """True/False if Yahoo shows (no) Nifty trading on `day`; None if it cannot tell."""
    try:
        import yfinance as yf
        df = yf.Ticker(NIFTY).history(period="5d", interval="5m")
        if df is None or df.empty:
            return None
        last = df.index[-1]
        last_day = (last.tz_convert(IST) if last.tzinfo else last).date()
        return last_day == day
    except Exception:
        return None


def _wait_for_open(now: datetime) -> datetime:
    """Sleep until just after the opening bell (only used for catch-up runs starting 09:00-09:16)."""
    target = now.replace(hour=OPEN_AT.hour, minute=OPEN_AT.minute, second=30, microsecond=0)
    time.sleep(max(0.0, (target - now).total_seconds()))
    return now_ist()


def market_status(now: datetime | None = None, probe: bool = True, wait: bool = False) -> tuple[bool, str]:
    """(send_today, reason). `probe=False` skips the network check; `wait=True` lets a 09:00-09:16 run wait for the open."""
    now = now or now_ist()
    if now.weekday() >= 5:
        return False, f"it is {now:%A}: the Indian market is closed at weekends"
    if now.time() < TOO_EARLY:
        return False, "it is before 09:00 IST: the 09:20 run sends today's message"
    if probe:
        if wait and now.time() < OPEN_AT:
            now = _wait_for_open(now)
        if now.time() >= OPEN_AT and _nifty_traded_on(now.date()) is False:
            return False, "no NSE trading today (market holiday)"
    return True, "trading day"
