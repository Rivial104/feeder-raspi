"""Bird species offered for labelling photos (common visitors of Polish garden feeders)."""

from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True)
class Species:
    id: str
    name: str
    latin: str

    def to_dict(self) -> dict[str, str]:
        return {"id": self.id, "name": self.name, "latin": self.latin}


SPECIES: tuple[Species, ...] = (
    Species("great_tit", "Great tit", "Parus major"),
    Species("blue_tit", "Eurasian blue tit", "Cyanistes caeruleus"),
    Species("coal_tit", "Coal tit", "Periparus ater"),
    Species("marsh_tit", "Marsh tit", "Poecile palustris"),
    Species("long_tailed_tit", "Long-tailed tit", "Aegithalos caudatus"),
    Species("house_sparrow", "House sparrow", "Passer domesticus"),
    Species("tree_sparrow", "Eurasian tree sparrow", "Passer montanus"),
    Species("chaffinch", "Common chaffinch", "Fringilla coelebs"),
    Species("brambling", "Brambling", "Fringilla montifringilla"),
    Species("greenfinch", "European greenfinch", "Chloris chloris"),
    Species("goldfinch", "European goldfinch", "Carduelis carduelis"),
    Species("siskin", "Eurasian siskin", "Spinus spinus"),
    Species("hawfinch", "Hawfinch", "Coccothraustes coccothraustes"),
    Species("bullfinch", "Eurasian bullfinch", "Pyrrhula pyrrhula"),
    Species("yellowhammer", "Yellowhammer", "Emberiza citrinella"),
    Species("nuthatch", "Eurasian nuthatch", "Sitta europaea"),
    Species("great_spotted_woodpecker", "Great spotted woodpecker", "Dendrocopos major"),
    Species("blackbird", "Common blackbird", "Turdus merula"),
    Species("fieldfare", "Fieldfare", "Turdus pilaris"),
    Species("robin", "European robin", "Erithacus rubecula"),
    Species("collared_dove", "Eurasian collared dove", "Streptopelia decaocto"),
    Species("starling", "Common starling", "Sturnus vulgaris"),
    Species("jay", "Eurasian jay", "Garrulus glandarius"),
    Species("magpie", "Eurasian magpie", "Pica pica"),
    Species("other_bird", "Other bird", ""),
    Species("not_a_bird", "Not a bird", ""),
)

SPECIES_BY_ID: dict[str, Species] = {s.id: s for s in SPECIES}


def is_known(species_id: str) -> bool:
    return species_id in SPECIES_BY_ID
