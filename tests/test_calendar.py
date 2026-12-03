"""Validation du .ics généré. Lancer : pytest -q"""
import re
import sys
from datetime import datetime, time, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

import icalendar
import pytest

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
import build  # noqa: E402

PARIS = ZoneInfo("Europe/Paris")
REFERENCE = ROOT / "reference" / "rappels-spirituels-yom-v8.ics"


@pytest.fixture(scope="module")
def events():
    return build.load_events()


@pytest.fixture(scope="module")
def raw(events):
    return build.build(events).encode("utf-8")


def test_committed_file_is_up_to_date(raw):
    assert build.OUTPUT.read_bytes() == raw, "Relancer python build.py"


def test_crlf_everywhere(raw):
    assert raw.endswith(b"\r\n")
    assert b"\n" not in raw.replace(b"\r\n", b"")
    assert b"\r" not in raw.replace(b"\r\n", b"")


def test_lines_max_75_bytes(raw):
    long = [l for l in raw.split(b"\r\n") if len(l) > 75]
    assert not long, long


def test_header(raw):
    text = raw.decode("utf-8")
    for line in build.HEADER:
        assert line + "\r\n" in text


def test_structure(raw, events):
    cal = icalendar.Calendar.from_ical(raw)
    vevents = cal.walk("VEVENT")
    assert len(vevents) == len(events)
    uids = [str(e["UID"]) for e in vevents]
    assert len(set(uids)) == len(uids)
    for e, src in zip(vevents, events):
        n = src.get("alerte") or []
        assert len(e.walk("VALARM")) == (1 if isinstance(n, str) else len(n)), e["UID"]
        assert e["STATUS"] == "CONFIRMED" and "DTSTAMP" in e
    if any(isinstance(e["DTSTART"].dt, datetime) for e in vevents):
        assert cal.walk("VTIMEZONE")


def test_triggers_relative_hours_only(raw):
    text = raw.decode("utf-8").replace("\r\n ", "")
    triggers = re.findall(r"^TRIGGER[^\r]*", text, re.M)
    assert triggers
    for t in triggers:
        assert re.fullmatch(r"TRIGGER:-?PT(\d+H)?(\d+M)?(\d+S)?", t), t


def test_fold_counts_bytes():
    folded = build.fold("DESCRIPTION:" + "é" * 80)
    assert all(len(l.encode()) <= 75 for l in folded.split("\r\n"))
    assert folded.replace("\r\n ", "") == "DESCRIPTION:" + "é" * 80


def test_trigger_handles_dst():
    # alerte samedi 24/10 18:00 (CEST) pour lundi 26/10 20:00 (CET) : 51 h réelles
    ev = {"id": "x", "titre": "t", "debut": "2026-10-26 20:00", "fin": "2026-10-26 21:00",
          "alerte": "2026-10-24 18:00", "dtstamp": "20260101T000000Z"}
    assert "TRIGGER:-PT51H" in build.event_lines(ev)


def test_several_alerts():
    ev = {"id": "x", "titre": "t", "debut": "2026-12-11 21:00", "fin": "2026-12-11 23:59",
          "alerte": ["veille 18:00", "2026-12-07 09:00"], "dtstamp": "20260101T000000Z"}
    lines = build.event_lines(ev)
    assert lines.count("BEGIN:VALARM") == 2
    assert "TRIGGER:-PT27H" in lines and "TRIGGER:-PT108H" in lines


@pytest.mark.parametrize("alerte,trigger", [
    ("0min avant", "PT0S"), ("5min avant", "-PT5M"), ("2h avant", "-PT2H"),
    ("1j avant", "-PT24H"), ("7j avant", "-PT168H"),
    ("2j avant 09:00", "-PT59H30M"),
])
def test_ios_alerts(alerte, trigger):
    ev = {"id": "x", "titre": "t", "debut": "2026-12-11 20:30", "fin": "2026-12-11 21:30",
          "alerte": alerte, "dtstamp": "20260101T000000Z"}
    assert f"TRIGGER:{trigger}" in build.event_lines(ev)


def test_lieu_becomes_location():
    ev = {"id": "x", "titre": "t", "debut": "2026-10-26 20:00", "fin": "2026-10-26 21:00",
          "lieu": "Mosquée, 12 rue de l'Exemple; Paris", "dtstamp": "20260101T000000Z"}
    ics = ("BEGIN:VCALENDAR\r\nVERSION:2.0\r\n" + "\r\n".join(build.event_lines(ev))
           + "\r\nEND:VCALENDAR\r\n").encode()
    loc = icalendar.Calendar.from_ical(ics).walk("VEVENT")[0]["LOCATION"]
    assert str(loc) == "Mosquée, 12 rue de l'Exemple; Paris"


def _snapshot(ics_bytes, only):
    """Contenu effectif par UID, dont l'heure réelle de l'alerte."""
    out = {}
    for e in icalendar.Calendar.from_ical(ics_bytes).walk("VEVENT"):
        if str(e["UID"]) not in only:
            continue
        start = e["DTSTART"].dt
        anchor = start if isinstance(start, datetime) else datetime.combine(start, time(0), PARIS)
        alarm = e.walk("VALARM")[0]
        out[str(e["UID"])] = dict(
            summary=str(e["SUMMARY"]), description=str(e.get("DESCRIPTION", "")),
            categories=[str(c) for c in e["CATEGORIES"].cats], start=start,
            end=e["DTEND"].dt, transp=str(e["TRANSP"]), dtstamp=e["DTSTAMP"].dt,
            alarm_text=str(alarm["DESCRIPTION"]),
            alarm_at=anchor + alarm["TRIGGER"].dt,
        )
    return out


@pytest.mark.skipif(not REFERENCE.exists(), reason="référence absente")
def test_non_regression_vs_reference(raw):
    # Ne compare que les UID de la référence : les événements ajoutés depuis sont libres,
    # mais un événement de la référence modifié volontairement fera échouer ce test
    # -> dans ce cas, mettre à jour EXPECTED_CHANGES (ou EXPECTED_REMOVALS) ci-dessous.
    data = REFERENCE.read_bytes()
    uids = {str(e["UID"]) for e in icalendar.Calendar.from_ical(data).walk("VEVENT")}
    ref, new = _snapshot(data, uids), _snapshot(raw, uids - EXPECTED_CHANGES - EXPECTED_REMOVALS)
    present = {str(e["UID"]) for e in icalendar.Calendar.from_ical(raw).walk("VEVENT")}
    for uid, ref_ev in ref.items():
        if uid in EXPECTED_REMOVALS:
            continue
        assert uid in present, f"{uid} supprimé"
        if uid in EXPECTED_CHANGES:
            continue
        assert new[uid] == ref_ev, uid


# UID de la référence supprimés volontairement depuis la v8.
EXPECTED_REMOVALS = set()

# UID de la référence modifiés volontairement depuis la v8 (ils doivent rester présents).
EXPECTED_CHANGES = {
    "evt-20261214-programme@etudes.local",
    "evt-20270111-programme@etudes.local",
    "evt-20261130-programme@etudes.local",
    "evt-20261207-programme@etudes.local",
    "evt-20261221-programme@etudes.local",
    "evt-20261228-programme@etudes.local",
    "evt-20270104-programme@etudes.local",
    "evt-20270118-programme@etudes.local",
    "evt-20270125-programme@etudes.local",
}
