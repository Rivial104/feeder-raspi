from feeder.vision.species import (
    LEGACY_IDS,
    SPECIES,
    SPECIES_BY_ID,
    display_name,
    is_known,
)


def test_ids_unique_latin_and_specials_last():
    ids = [s.id for s in SPECIES]
    assert len(ids) == len(set(ids)) == len(SPECIES_BY_ID)
    assert ids[-2:] == ["other_bird", "not_a_bird"]
    for s in SPECIES[:-2]:
        assert s.id == s.latin.lower().replace(" ", "_")
        assert s.name and s.latin


def test_breeding_list_is_complete_enough():
    assert len(SPECIES) > 220  # the breeding birds of Poland + winter feeder visitors
    for latin in (
        "Parus major",
        "Cyanistes caeruleus",
        "Ciconia ciconia",
        "Strix aluco",
        "Fringilla montifringilla",
        "Bombycilla garrulus",
    ):
        assert latin.lower().replace(" ", "_") in SPECIES_BY_ID


def test_polish_names_and_display():
    assert SPECIES_BY_ID["parus_major"].name == "Bogatka"
    assert SPECIES_BY_ID["fringilla_coelebs"].name == "Zięba"
    assert display_name("parus_major") == "Bogatka · Parus major"
    assert display_name("other_bird") == "Inny ptak"
    assert display_name("dodo") == "dodo"
    assert SPECIES_BY_ID["parus_major"].to_dict() == {
        "id": "parus_major",
        "name": "Bogatka",
        "latin": "Parus major",
        "common": True,
    }


def test_common_feeder_birds_flagged():
    common = {s.id for s in SPECIES if s.common}
    assert {"parus_major", "cyanistes_caeruleus", "sitta_europaea", "passer_montanus"} <= common
    assert "ciconia_ciconia" not in common


def test_legacy_ids_map_to_known_species():
    assert all(is_known(new) for new in LEGACY_IDS.values())
    assert not any(is_known(old) for old in LEGACY_IDS)
    assert LEGACY_IDS["great_tit"] == "parus_major"
