"""Tests for the species catalogue."""

from __future__ import annotations

from feeder.vision.species import SPECIES, SPECIES_BY_ID, Species, is_known


def test_catalogue_shape() -> None:
    ids = [s.id for s in SPECIES]
    assert len(ids) == len(set(ids)) == len(SPECIES_BY_ID)
    assert ids[0] == "great_tit" and ids[-2:] == ["other_bird", "not_a_bird"]
    assert SPECIES_BY_ID["robin"] == Species("robin", "European robin", "Erithacus rubecula")
    assert SPECIES_BY_ID["not_a_bird"].latin == ""


def test_to_dict_and_is_known() -> None:
    assert SPECIES_BY_ID["jay"].to_dict() == {
        "id": "jay",
        "name": "Eurasian jay",
        "latin": "Garrulus glandarius",
    }
    assert is_known("magpie") and not is_known("dodo") and not is_known("")
