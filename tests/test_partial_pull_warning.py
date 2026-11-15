"""Tests for the 2026-11-15 fix, Neko's live report:
"Lilly only shows me basket ball why can't we get this
right boath sports."

The bug: a pull fetched NBA then NFL, and when the NFL
fetch FAILED (a 401 — which on the free tier is also what
"the 500 monthly credits are used up" looks like) while NBA
answered (often free, from the 6-hour disk cache), the app
showed NBA only with NO warning. The note carried only the
NBA result's message; every NFL failure branch was silent.

Covered here:
- a failed sport is NAMED in the pull note, with the
  reason, in plain words ("⚠️ NFL didn't load: ... —
  showing NBA only."), symmetrically for either sport;
- the warning rides into the STORED slate's note, so
  re-opening the app still says why a sport is missing;
- a 401 no longer claims "the key is not valid" — the
  message covers both real causes (key rejected OR free
  monthly credits used up; credits reset on the 1st).

The PINs below ("1111" / "2222") are FAKE test values. The
real PINs exist only in Neko's Streamlit secrets.
"""

from __future__ import annotations

import json
from datetime import datetime, time, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

from kings_picks.model import Prop
from kings_picks.odds_api import (
    KEY_REJECTED_MESSAGE,
    AltResult,
    ApiResult,
    OddsApiClient,
)

APP_PATH = Path(__file__).resolve().parent.parent / "app.py"
FAKE_SECRETS = {"KING_PIN": "1111", "KOHEN_PIN": "2222"}
DETROIT = ZoneInfo("America/Detroit")


# ---------- fake HTTP (same shape as test_drops.py) ----------


class _Resp:
    def __init__(self, payload, status=200):
        self._payload = payload
        self.status_code = status
        self.headers = {
            "x-requests-used": "500",
            "x-requests-remaining": "0",
        }
        self.text = ""

    def json(self):
        return self._payload


class _FakeSession:
    def __init__(self, handler):
        self.handler = handler
        self.calls = []

    def get(self, url, params=None, timeout=None):
        self.calls.append((url, dict(params or {})))
        return self.handler(url, params or {})


# ---------- the 401 wording ----------


def _assert_honest_401(result):
    assert not result.ok
    # Both causes named, the reset date named, and the old
    # misleading claim gone.
    assert "credits are used up" in result.message
    assert "reset on the 1st" in result.message
    assert "key is not valid" not in result.message


def test_list_events_401_names_both_causes(tmp_path):
    session = _FakeSession(lambda url, params: _Resp({}, status=401))
    client = OddsApiClient(api_key="TESTKEY", cache_dir=tmp_path, session=session)
    _assert_honest_401(client.list_events("NBA"))


def test_fetch_props_401_on_the_events_call_names_both_causes(tmp_path):
    session = _FakeSession(lambda url, params: _Resp({}, status=401))
    client = OddsApiClient(api_key="TESTKEY", cache_dir=tmp_path, session=session)
    result = client.fetch_props("NFL", force_refresh=True)
    _assert_honest_401(result)
    assert result.props == []


def test_fetch_props_401_on_a_priced_call_names_both_causes(tmp_path):
    events = [{
        "id": "evt123",
        "commence_time": "2026-11-15T18:00:00Z",
        "home_team": "Lions", "away_team": "Packers",
    }]

    def handler(url, params):
        if url.endswith("/events"):
            return _Resp(events)
        return _Resp({}, status=401)

    session = _FakeSession(handler)
    client = OddsApiClient(api_key="TESTKEY", cache_dir=tmp_path, session=session)
    _assert_honest_401(client.fetch_props("NFL", force_refresh=True))


def test_fetch_alternates_401_names_both_causes(tmp_path):
    session = _FakeSession(lambda url, params: _Resp({}, status=401))
    client = OddsApiClient(api_key="TESTKEY", cache_dir=tmp_path, session=session)
    _assert_honest_401(client.fetch_alternates("NBA", "evt123", "player_points"))


# ---------- the app: one sport fails, the other answers ----------


class _FakeStore:
    """StatsStore stand-in: no feeds, so scoring is odds-only
    and nothing tries the network."""

    def nfl_logs(self):
        return None

    def nba_logs(self):
        return None


def _run_app(secrets=None):
    from streamlit.testing.v1 import AppTest

    at = AppTest.from_file(str(APP_PATH), default_timeout=30)
    if secrets:
        for key, value in secrets.items():
            at.secrets[key] = value
    at.run()
    assert not at.exception, f"app raised: {at.exception}"
    at.session_state["stats_store"] = _FakeStore()
    return at


def _login_as_king(at):
    at.button(key="login-king").click().run()
    at.text_input(key="pin_entry").set_value("1111")
    matches = [b for b in at.button if b.label == "Log in"]
    assert matches, "no Log in button"
    matches[0].click().run()
    assert not at.exception, f"app raised: {at.exception}"
    assert at.session_state["active_profile"] == "King"
    return at


def _sport_props(sport, prop_label):
    today = datetime.now(DETROIT).date()
    commence = datetime.combine(
        today, time(19, 0), tzinfo=DETROIT
    ).isoformat()
    props = []
    for i in range(14):
        for side in ("Over", "Under"):
            props.append(Prop(
                player=f"Fixture{i}", sport=sport, prop=prop_label,
                side=side, line=10.5 + i, odds=-110 - (i % 5) * 10,
                bookmaker="FixtureBook", event=f"Team{i} vs Team{i + 1}",
                event_id="evt-fixture", commence_time=commence,
                source="live",
            ))
    return props


def _pull_with_one_sport_down(monkeypatch, tmp_path, down_sport):
    """Run one Dashboard pull where `down_sport`'s fetch
    fails with the real 401 message and the other sport
    answers with a full board. Returns the AppTest."""
    (tmp_path / "data").mkdir(exist_ok=True)
    monkeypatch.chdir(tmp_path)
    boards = {
        "NBA": _sport_props("NBA", "Points"),
        "NFL": _sport_props("NFL", "Passing Yards"),
    }

    def fetch_props(self, sport, force_refresh=False, max_events=12, game_date=None):
        if sport == down_sport:
            return ApiResult(False, KEY_REJECTED_MESSAGE)
        return ApiResult(
            True, f"Fetched live {sport} props.",
            props=list(boards[sport]),
            requests_remaining="0 of 500 requests left this month (500 used)",
        )

    def fetch_alternates(self, sport, event_id, market_key, force_refresh=False):
        return AltResult(True, "fixture alternates", prices=[])

    monkeypatch.setattr(OddsApiClient, "has_key", property(lambda self: True))
    monkeypatch.setattr(OddsApiClient, "fetch_props", fetch_props)
    monkeypatch.setattr(OddsApiClient, "fetch_alternates", fetch_alternates)
    monkeypatch.setattr(
        OddsApiClient, "resolve_event_id",
        lambda self, sport, event_label, commence_time="": "evt-fixture",
    )

    at = _login_as_king(_run_app(FAKE_SECRETS))
    run = [b for b in at.button if "Run the algorithm" in b.label]
    assert run, "run button missing"
    run[0].click().run()
    assert not at.exception, f"app raised: {at.exception}"
    return at


def test_nfl_down_names_nfl_and_shows_nba_only(tmp_path, monkeypatch):
    at = _pull_with_one_sport_down(monkeypatch, tmp_path, down_sport="NFL")
    # The pull still counts as live — NBA answered — but the
    # note says, out loud, that the NFL didn't load and why.
    assert at.session_state["mode"] == "live"
    note = at.session_state["note"]
    assert "⚠️ NFL didn't load" in note
    assert "credits are used up" in note  # the failure reason rides along
    assert "showing NBA only" in note
    raw = at.session_state["raw_props"]
    assert raw and all(p.sport == "NBA" for p in raw)
    # And the warning is in the STORED slate too: re-opening
    # the app still explains the missing sport.
    stored = json.loads((tmp_path / "data" / "current_slate.json").read_text())
    assert "⚠️ NFL didn't load" in stored["note"]


def test_nba_down_names_nba_and_shows_nfl_only(tmp_path, monkeypatch):
    at = _pull_with_one_sport_down(monkeypatch, tmp_path, down_sport="NBA")
    assert at.session_state["mode"] == "live"
    note = at.session_state["note"]
    assert "⚠️ NBA didn't load" in note
    assert "credits are used up" in note
    assert "showing NFL only" in note
    raw = at.session_state["raw_props"]
    assert raw and all(p.sport == "NFL" for p in raw)
    stored = json.loads((tmp_path / "data" / "current_slate.json").read_text())
    assert "⚠️ NBA didn't load" in stored["note"]
