"""Stored facility coordinates and "nearest first" for the patient's facility list.

Coordinates are stored once in the Faridabad directory (no map service is called per request). With the patient's
latitude and longitude, the list is sorted by straight-line distance; without them it stays as before (by name).
"""

import math

import pytest

from app.modules.facilities import directory
from app.modules.facilities.router import in_reach, nearest_first, patient_origin, stored_distance
from app.modules.facilities.search import km_between

FARIDABAD = {"lat": (28.15, 28.65), "lon": (77.10, 77.60)}  # a box around the district (Mohna is at 28.22)


def placed() -> list[dict]:
    return [f for f in directory.find(state="Haryana", district="Faridabad") if f["latitude"] is not None]


def test_most_facilities_have_stored_coordinates_inside_faridabad() -> None:
    rows = placed()
    assert len(rows) == 36  # 41 in the directory; 5 not placed yet stay null rather than guessed
    for f in rows:
        assert FARIDABAD["lat"][0] < f["latitude"] < FARIDABAD["lat"][1], f["name"]  # also catches lat/lon swapped
        assert FARIDABAD["lon"][0] < f["longitude"] < FARIDABAD["lon"][1], f["name"]
        assert f["locationAccuracy"] in ("PLACE", "AREA")


def test_a_facility_without_coordinates_gets_no_distance() -> None:
    missing = [f for f in directory.find(state="Haryana", district="Faridabad") if f["latitude"] is None]
    assert missing and all(stored_distance(f, (28.4, 77.3)) is None for f in missing)
    assert all(f["locationAccuracy"] is None for f in missing)


def test_distance_math() -> None:
    assert km_between(28.0, 77.0, 28.0, 77.0) == 0.0
    assert km_between(29.0, 77.0, 28.0, 77.0) == pytest.approx(111.2, abs=0.1)  # one degree of latitude


@pytest.mark.parametrize(
    ("params", "origin"),
    [
        ({"latitude": "28.3401234", "longitude": "77.3605678"}, (28.34, 77.361)),  # rounded to about 100 m
        ({"latitude": "28.34"}, None),  # both are needed
        ({"latitude": "", "longitude": ""}, None),
        ({"latitude": "abc", "longitude": "77.36"}, None),
        ({"latitude": "128.3", "longitude": "77.36"}, None),  # not a latitude
        ({}, None),
    ],
)
def test_the_patient_position_is_read_only_when_complete_and_rounded(params: dict, origin: tuple | None) -> None:
    assert patient_origin(params) == origin


def test_nearest_first_from_a_facility_is_that_facility() -> None:
    rows = placed()
    mohna = next(f for f in rows if "Mohna" in f["name"])
    origin = patient_origin({"latitude": str(mohna["latitude"]), "longitude": str(mohna["longitude"])})
    listed = nearest_first([{"name": f["name"], "distanceKm": stored_distance(f, origin)} for f in rows])
    assert listed[0]["name"] == mohna["name"] and listed[0]["distanceKm"] < 0.2
    distances = [f["distanceKm"] for f in listed]
    assert distances == sorted(distances)


def test_facilities_without_a_distance_come_last_by_name() -> None:
    rows = [
        {"name": "Zeta", "distanceKm": None},
        {"name": "Alpha", "distanceKm": None},
        {"name": "Far", "distanceKm": 9.5},
        {"name": "Near", "distanceKm": 1.2},
    ]
    assert [r["name"] for r in nearest_first(rows)] == ["Near", "Far", "Alpha", "Zeta"]


def test_area_points_say_so() -> None:
    sdh = next(f for f in placed() if "BALLABGARH" in f["name"].upper() and "SUB" in f["name"].upper())
    assert sdh["locationAccuracy"] == "AREA"  # only the town centre is known: its distance is approximate
    assert math.isfinite(sdh["latitude"]) and math.isfinite(sdh["longitude"])


def test_a_position_far_from_the_district_is_not_used() -> None:
    rows = placed()
    bengaluru = patient_origin({"latitude": "12.97", "longitude": "77.59"})
    assert not in_reach([{"distanceKm": stored_distance(f, bengaluru)} for f in rows])  # about 1,700 km away
    ballabgarh = patient_origin({"latitude": "28.34", "longitude": "77.32"})
    assert in_reach([{"distanceKm": stored_distance(f, ballabgarh)} for f in rows])
    assert not in_reach([{"distanceKm": None}])
