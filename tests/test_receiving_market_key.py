"""Tests for the 2026-11-15 ROOT-CAUSE fix: "Lilly only
shows basketball."

The morning fix made a FAILED sport warn on the board.
The failure kept happening anyway, because the NFL pull
was not failing — it was "succeeding" empty:

- kings_picks/odds_api.py asked The Odds API for the
  market key "player_receiving_yds". That key does not
  exist; the real one is "player_reception_yds". Every
  NFL per-event props call therefore came back 422.
- fetch_props filed each 422 under "props not offered
  for this game" and returned ok=True with ZERO NFL
  props, so neither the failure warning nor any other
  signal fired. NBA's market keys are all real, which
  is why basketball always worked.

Covered here:
- PROP_MARKETS / MARKET_LABELS use the real key, the
  label still reads "Receiving Yards", and the wrong
  key appears nowhere in the package code or app.py;
- when EVERY event for a sport 422s, fetch_props'
  message says the request itself was rejected (and
  names the 422s) instead of reading as per-game noise;
- load_props warns when a sport returns ok=True with
  ZERO props while the other sport produced props
  ("⚠️ NFL loaded no props: ... — showing NBA only."),
  symmetrically for either sport.

The PINs below ("1111" / "2222") are FAKE test values.
The real PINs exist only in Neko's Streamlit secrets.
"""

from __future__ import annotations

import json
from datetime import datetime, time
from pathlib import Path
from zoneinfo import ZoneInfo

from kings_picks.model import Prop
from kings_picks.odds_api import (
    LABEL_TO_MARKET,
    MARKET_LABELS,
    PROP_MARKETS,
    AltResult,
    ApiResult,
    OddsApiClient,
    market_key_for_label,
)

APP_PATH = Path(__file__).resolve().parent.parent / "app.py"
PACKAGE_DIR = Path(__file__).resolve().parent.parent / "kings_picks"
FAKE_SECRETS = {"KING_PIN": "1111", "KOHEN_PIN": "2222"}
DETROIT = ZoneInfo("America/Detroit")
WRONG_KEY = "player_receiving" + "_yds"  # split so this file stays clean too


# ---------- (a) the market key itself ----------


def test_nfl_receiving_yards_uses_the_real_api_key():
    assert "player_reception_yds" in PROP_MARKETS["NFL"]
    assert WRONG_KEY not in PROP_MARKETS["NFL"]
    assert MARKET_LABELS["player_reception_yds"] == "Receiving Yards"
    # The reverse map (label -> key, used for alternate
    # lines) resolves to the real key too.
    assert LABEL_TO_MARKET["Receiving Yards"] == "player_reception_yds"
    assert market_key_for_label("Receiving Yards") == "player_reception_yds"


def test_wrong_market_key_appears_nowhere_in_code():
    offenders = []
    for path in sorted(PACKAGE_DIR.rglob("*.py")):
        if WRONG_KEY in path.read_text():
            offenders.append(str(path))
    if WRONG_KEY in APP_PATH.read_text():
        offenders.append(str(APP_PATH))
    assert offenders == []


# ---------- (c) every event 422s -> the message says so ----------


class _Resp:
    def __init__(self, payload, status=200):
        self._payload = payload
        self.status_code = status
        self.headers = {
            "x-requests-used": "12",
            "x-requests-remaining": "488",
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


def test_fetch_props_all_events_422_message_names_the_rejection(tmp_path):
    events = [
        {
            "id": "evt1",
            "commence_time": "2026-11-15T18:00:00Z",
            "home_team": "Lions", "away_team": "Packers",
        },
        {
            "id": "evt2",
            "commence_time": "2026-11-15T21:00:00Z",
            "home_team": "Bears", "away_team": "Vikings",
        },
    ]

    def handler(url, params):
        if url.endswith("/events"):
            return _Resp(events)
        return _Resp({}, status=422)

    session = _FakeSession(handler)
    client = OddsApiClient(api_key="TESTKEY", cache_dir=tmp_path, session=session)
    result = client.fetch_props("NFL", force_refresh=True)
    # The per-event contract is unchanged (ok=True, empty
    # props) — what changed is the MESSAGE: a total 422
    # refusal is named as one, not filed as game-by-game
    # "props not offered" noise.
    assert result.ok
    assert result.props == []
    assert "422" in result.message
    assert "rejected all 2 NFL games" in result.message
    assert "props not offered" not in result.message


# ---------- (b) ok-but-empty sport warns in load_props ----------


class _FakeStore:
    """StatsStore stand-in: no feeds, so scoring is
    odds-only and nothing tries the network."""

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


def _pull_with_one_sport_empty(monkeypatch, tmp_path, empty_sport):
    """Run one Dashboard pull where `empty_sport`'s fetch
    returns ok=True with ZERO props (the all-422 shape)
    and the other sport answers with a full board.
    Returns the AppTest."""
    (tmp_path / "data").mkdir(exist_ok=True)
    monkeypatch.chdir(tmp_path)
    boards = {
        "NBA": _sport_props("NBA", "Points"),
        "NFL": _sport_props("NFL", "Passing Yards"),
    }

    def fetch_props(self, sport, force_refresh=False, max_events=12, game_date=None):
        if sport == empty_sport:
            return ApiResult(
                True,
                f"The Odds API rejected all 12 {sport} games with 422 "
                f"errors — the request itself was refused, so no "
                f"{sport} props could load.",
                props=[],
            )
        return ApiResult(
            True, f"Fetched live {sport} props.",
            props=list(boards[sport]),
            requests_remaining="488 of 500 requests left this month (12 used)",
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


def test_nfl_empty_ok_warns_and_shows_nba_only(tmp_path, monkeypatch):
    at = _pull_with_one_sport_empty(monkeypatch, tmp_path, empty_sport="NFL")
    # Still a live pull — NBA answered — but the board
    # says out loud that the NFL loaded no props, and the
    # sport's own message (the 422 refusal) rides along.
    assert at.session_state["mode"] == "live"
    note = at.session_state["note"]
    assert "⚠️ NFL loaded no props" in note
    assert "422" in note
    assert "showing NBA only" in note
    raw = at.session_state["raw_props"]
    assert raw and all(p.sport == "NBA" for p in raw)
    # The warning is in the STORED slate too.
    stored = json.loads((tmp_path / "data" / "current_slate.json").read_text())
    assert "⚠️ NFL loaded no props" in stored["note"]


def test_nba_empty_ok_warns_and_shows_nfl_only(tmp_path, monkeypatch):
    at = _pull_with_one_sport_empty(monkeypatch, tmp_path, empty_sport="NBA")
    assert at.session_state["mode"] == "live"
    note = at.session_state["note"]
    assert "⚠️ NBA loaded no props" in note
    assert "showing NFL only" in note
    raw = at.session_state["raw_props"]
    assert raw and all(p.sport == "NFL" for p in raw)
    stored = json.loads((tmp_path / "data" / "current_slate.json").read_text())
    assert "⚠️ NBA loaded no props" in stored["note"]
