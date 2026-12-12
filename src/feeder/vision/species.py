"""Bird species offered for labelling photos: Polish and Latin names.

The list covers the birds that breed in Poland (regular breeders plus some rare ones), and a few
regular winter visitors that come to feeders (brambling, waxwing). ``common`` marks typical
feeder visitors: the labelling UI suggests them before anything is typed.

Ids are the Latin names in snake case (``parus_major``): stable, unique and language-neutral.
"""

from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True)
class Species:
    id: str
    name: str  # Polish
    latin: str
    common: bool = False  # typical feeder visitor

    def to_dict(self) -> dict[str, str | bool]:
        return {"id": self.id, "name": self.name, "latin": self.latin, "common": self.common}


def _sp(name: str, latin: str, common: bool = False) -> Species:
    return Species(latin.lower().replace(" ", "_"), name, latin, common)


C = True  # readability: typical feeder visitor

# Roughly in systematic order (as in field guides).
_BIRDS: tuple[Species, ...] = (
    # kaczkowate
    _sp("Łabędź niemy", "Cygnus olor"),
    _sp("Łabędź krzykliwy", "Cygnus cygnus"),
    _sp("Gęgawa", "Anser anser"),
    _sp("Bernikla kanadyjska", "Branta canadensis"),
    _sp("Ohar", "Tadorna tadorna"),
    _sp("Mandarynka", "Aix galericulata"),
    _sp("Płaskonos", "Spatula clypeata"),
    _sp("Cyranka", "Spatula querquedula"),
    _sp("Krakwa", "Mareca strepera"),
    _sp("Świstun", "Mareca penelope"),
    _sp("Krzyżówka", "Anas platyrhynchos"),
    _sp("Rożeniec", "Anas acuta"),
    _sp("Cyraneczka", "Anas crecca"),
    _sp("Hełmiatka", "Netta rufina"),
    _sp("Głowienka", "Aythya ferina"),
    _sp("Podgorzałka", "Aythya nyroca"),
    _sp("Czernica", "Aythya fuligula"),
    _sp("Gągoł", "Bucephala clangula"),
    _sp("Bielaczek", "Mergellus albellus"),
    _sp("Nurogęś", "Mergus merganser"),
    _sp("Szlachar", "Mergus serrator"),
    # kuraki
    _sp("Jarząbek", "Tetrastes bonasia"),
    _sp("Cietrzew", "Lyrurus tetrix"),
    _sp("Głuszec", "Tetrao urogallus"),
    _sp("Kuropatwa", "Perdix perdix"),
    _sp("Przepiórka", "Coturnix coturnix"),
    _sp("Bażant", "Phasianus colchicus"),
    # perkozy
    _sp("Perkozek", "Tachybaptus ruficollis"),
    _sp("Perkoz dwuczuby", "Podiceps cristatus"),
    _sp("Perkoz rdzawoszyi", "Podiceps grisegena"),
    _sp("Zausznik", "Podiceps nigricollis"),
    # gołębie
    _sp("Gołąb skalny (miejski)", "Columba livia", C),
    _sp("Siniak", "Columba oenas"),
    _sp("Grzywacz", "Columba palumbus", C),
    _sp("Turkawka", "Streptopelia turtur"),
    _sp("Sierpówka", "Streptopelia decaocto", C),
    # lelki, jerzyki, kukułki
    _sp("Lelek", "Caprimulgus europaeus"),
    _sp("Jerzyk", "Apus apus"),
    _sp("Kukułka", "Cuculus canorus"),
    # chruściele, żurawie
    _sp("Wodnik", "Rallus aquaticus"),
    _sp("Derkacz", "Crex crex"),
    _sp("Kropiatka", "Porzana porzana"),
    _sp("Zielonka", "Zapornia parva"),
    _sp("Karliczka", "Zapornia pusilla"),
    _sp("Kokoszka", "Gallinula chloropus"),
    _sp("Łyska", "Fulica atra"),
    _sp("Żuraw", "Grus grus"),
    # siewkowe
    _sp("Ostrygojad", "Haematopus ostralegus"),
    _sp("Szczudłak", "Himantopus himantopus"),
    _sp("Szablodziób", "Recurvirostra avosetta"),
    _sp("Czajka", "Vanellus vanellus"),
    _sp("Sieweczka obrożna", "Charadrius hiaticula"),
    _sp("Sieweczka rzeczna", "Charadrius dubius"),
    _sp("Sieweczka morska", "Charadrius alexandrinus"),
    _sp("Kulik wielki", "Numenius arquata"),
    _sp("Rycyk", "Limosa limosa"),
    _sp("Batalion", "Calidris pugnax"),
    _sp("Biegus zmienny", "Calidris alpina"),
    _sp("Słonka", "Scolopax rusticola"),
    _sp("Dubelt", "Gallinago media"),
    _sp("Kszyk", "Gallinago gallinago"),
    _sp("Brodziec piskliwy", "Actitis hypoleucos"),
    _sp("Samotnik", "Tringa ochropus"),
    _sp("Brodziec leśny", "Tringa glareola"),
    _sp("Krwawodziób", "Tringa totanus"),
    # mewy, rybitwy
    _sp("Mewa mała", "Hydrocoloeus minutus"),
    _sp("Śmieszka", "Chroicocephalus ridibundus"),
    _sp("Mewa czarnogłowa", "Ichthyaetus melanocephalus"),
    _sp("Mewa pospolita", "Larus canus"),
    _sp("Mewa srebrzysta", "Larus argentatus"),
    _sp("Mewa białogłowa", "Larus cachinnans"),
    _sp("Rybitwa białoczelna", "Sternula albifrons"),
    _sp("Rybitwa białowąsa", "Chlidonias hybrida"),
    _sp("Rybitwa białoskrzydła", "Chlidonias leucopterus"),
    _sp("Rybitwa czarna", "Chlidonias niger"),
    _sp("Rybitwa czubata", "Thalasseus sandvicensis"),
    _sp("Rybitwa rzeczna", "Sterna hirundo"),
    # bociany, kormorany, czaple
    _sp("Bocian czarny", "Ciconia nigra"),
    _sp("Bocian biały", "Ciconia ciconia"),
    _sp("Kormoran", "Phalacrocorax carbo"),
    _sp("Warzęcha", "Platalea leucorodia"),
    _sp("Bąk", "Botaurus stellaris"),
    _sp("Bączek", "Ixobrychus minutus"),
    _sp("Ślepowron", "Nycticorax nycticorax"),
    _sp("Czapla siwa", "Ardea cinerea"),
    _sp("Czapla purpurowa", "Ardea purpurea"),
    _sp("Czapla biała", "Ardea alba"),
    _sp("Czapla nadobna", "Egretta garzetta"),
    # szponiaste
    _sp("Rybołów", "Pandion haliaetus"),
    _sp("Trzmielojad", "Pernis apivorus"),
    _sp("Gadożer", "Circaetus gallicus"),
    _sp("Orlik grubodzioby", "Clanga clanga"),
    _sp("Orlik krzykliwy", "Clanga pomarina"),
    _sp("Orzełek włochaty", "Hieraaetus pennatus"),
    _sp("Orzeł przedni", "Aquila chrysaetos"),
    _sp("Błotniak stawowy", "Circus aeruginosus"),
    _sp("Błotniak zbożowy", "Circus cyaneus"),
    _sp("Błotniak łąkowy", "Circus pygargus"),
    _sp("Krogulec", "Accipiter nisus", C),
    _sp("Jastrząb", "Accipiter gentilis"),
    _sp("Kania czarna", "Milvus migrans"),
    _sp("Kania ruda", "Milvus milvus"),
    _sp("Bielik", "Haliaeetus albicilla"),
    _sp("Myszołów", "Buteo buteo"),
    # sowy
    _sp("Płomykówka", "Tyto alba"),
    _sp("Puchacz", "Bubo bubo"),
    _sp("Puszczyk", "Strix aluco"),
    _sp("Puszczyk uralski", "Strix uralensis"),
    _sp("Sóweczka", "Glaucidium passerinum"),
    _sp("Pójdźka", "Athene noctua"),
    _sp("Włochatka", "Aegolius funereus"),
    _sp("Uszatka", "Asio otus"),
    _sp("Uszatka błotna", "Asio flammeus"),
    # dudki, kraski, zimorodki, żołny
    _sp("Dudek", "Upupa epops"),
    _sp("Kraska", "Coracias garrulus"),
    _sp("Zimorodek", "Alcedo atthis"),
    _sp("Żołna", "Merops apiaster"),
    # dzięcioły
    _sp("Krętogłów", "Jynx torquilla"),
    _sp("Dzięcioł trójpalczasty", "Picoides tridactylus"),
    _sp("Dzięcioł średni", "Dendrocoptes medius"),
    _sp("Dzięciołek", "Dryobates minor"),
    _sp("Dzięcioł białogrzbiety", "Dendrocopos leucotos"),
    _sp("Dzięcioł białoszyi", "Dendrocopos syriacus"),
    _sp("Dzięcioł duży", "Dendrocopos major", C),
    _sp("Dzięcioł czarny", "Dryocopus martius"),
    _sp("Dzięcioł zielony", "Picus viridis"),
    _sp("Dzięcioł zielonosiwy", "Picus canus"),
    # sokoły
    _sp("Pustułka", "Falco tinnunculus"),
    _sp("Kobuz", "Falco subbuteo"),
    _sp("Sokół wędrowny", "Falco peregrinus"),
    # wróblowe
    _sp("Wilga", "Oriolus oriolus"),
    _sp("Gąsiorek", "Lanius collurio"),
    _sp("Dzierzba czarnoczelna", "Lanius minor"),
    _sp("Srokosz", "Lanius excubitor"),
    _sp("Sójka", "Garrulus glandarius", C),
    _sp("Sroka", "Pica pica", C),
    _sp("Orzechówka", "Nucifraga caryocatactes"),
    _sp("Kawka", "Coloeus monedula", C),
    _sp("Gawron", "Corvus frugilegus"),
    _sp("Czarnowron", "Corvus corone"),
    _sp("Wrona siwa", "Corvus cornix", C),
    _sp("Kruk", "Corvus corax"),
    _sp("Sosnówka", "Periparus ater", C),
    _sp("Czubatka", "Lophophanes cristatus", C),
    _sp("Sikora uboga", "Poecile palustris", C),
    _sp("Czarnogłówka", "Poecile montanus", C),
    _sp("Sikora lazurowa", "Cyanistes cyanus"),
    _sp("Modraszka", "Cyanistes caeruleus", C),
    _sp("Bogatka", "Parus major", C),
    _sp("Remiz", "Remiz pendulinus"),
    _sp("Wąsatka", "Panurus biarmicus"),
    _sp("Lerka", "Lullula arborea"),
    _sp("Skowronek", "Alauda arvensis"),
    _sp("Dzierlatka", "Galerida cristata"),
    _sp("Brzegówka", "Riparia riparia"),
    _sp("Dymówka", "Hirundo rustica"),
    _sp("Oknówka", "Delichon urbicum"),
    _sp("Raniuszek", "Aegithalos caudatus", C),
    _sp("Świstunka leśna", "Phylloscopus sibilatrix"),
    _sp("Wójcik", "Phylloscopus trochiloides"),
    _sp("Piecuszek", "Phylloscopus trochilus"),
    _sp("Pierwiosnek", "Phylloscopus collybita"),
    _sp("Brzęczka", "Locustella luscinioides"),
    _sp("Strumieniówka", "Locustella fluviatilis"),
    _sp("Świerszczak", "Locustella naevia"),
    _sp("Zaganiacz", "Hippolais icterina"),
    _sp("Wodniczka", "Acrocephalus paludicola"),
    _sp("Rokitniczka", "Acrocephalus schoenobaenus"),
    _sp("Łozówka", "Acrocephalus palustris"),
    _sp("Trzcinniczek", "Acrocephalus scirpaceus"),
    _sp("Trzciniak", "Acrocephalus arundinaceus"),
    _sp("Kapturka", "Sylvia atricapilla"),
    _sp("Gajówka", "Sylvia borin"),
    _sp("Jarzębatka", "Curruca nisoria"),
    _sp("Piegża", "Curruca curruca"),
    _sp("Cierniówka", "Curruca communis"),
    _sp("Zniczek", "Regulus ignicapilla"),
    _sp("Mysikrólik", "Regulus regulus"),
    _sp("Strzyżyk", "Troglodytes troglodytes"),
    _sp("Kowalik", "Sitta europaea", C),
    _sp("Pomurnik", "Tichodroma muraria"),
    _sp("Pełzacz leśny", "Certhia familiaris"),
    _sp("Pełzacz ogrodowy", "Certhia brachydactyla"),
    _sp("Szpak", "Sturnus vulgaris", C),
    _sp("Pluszcz", "Cinclus cinclus"),
    _sp("Drozd obrożny", "Turdus torquatus"),
    _sp("Kos", "Turdus merula", C),
    _sp("Kwiczoł", "Turdus pilaris", C),
    _sp("Śpiewak", "Turdus philomelos"),
    _sp("Paszkot", "Turdus viscivorus"),
    _sp("Muchołówka szara", "Muscicapa striata"),
    _sp("Rudzik", "Erithacus rubecula", C),
    _sp("Słowik rdzawy", "Luscinia megarhynchos"),
    _sp("Słowik szary", "Luscinia luscinia"),
    _sp("Podróżniczek", "Luscinia svecica"),
    _sp("Muchołówka mała", "Ficedula parva"),
    _sp("Muchołówka białoszyja", "Ficedula albicollis"),
    _sp("Muchołówka żałobna", "Ficedula hypoleuca"),
    _sp("Kopciuszek", "Phoenicurus ochruros"),
    _sp("Pleszka", "Phoenicurus phoenicurus"),
    _sp("Pokląskwa", "Saxicola rubetra"),
    _sp("Kląskawka", "Saxicola rubicola"),
    _sp("Białorzytka", "Oenanthe oenanthe"),
    _sp("Płochacz halny", "Prunella collaris"),
    _sp("Pokrzywnica", "Prunella modularis"),
    _sp("Wróbel", "Passer domesticus", C),
    _sp("Mazurek", "Passer montanus", C),
    _sp("Pliszka żółta", "Motacilla flava"),
    _sp("Pliszka cytrynowa", "Motacilla citreola"),
    _sp("Pliszka górska", "Motacilla cinerea"),
    _sp("Pliszka siwa", "Motacilla alba"),
    _sp("Świergotek polny", "Anthus campestris"),
    _sp("Świergotek łąkowy", "Anthus pratensis"),
    _sp("Świergotek drzewny", "Anthus trivialis"),
    _sp("Siwerniak", "Anthus spinoletta"),
    _sp("Zięba", "Fringilla coelebs", C),
    _sp("Grubodziób", "Coccothraustes coccothraustes", C),
    _sp("Dziwonia", "Carpodacus erythrinus"),
    _sp("Gil", "Pyrrhula pyrrhula", C),
    _sp("Dzwoniec", "Chloris chloris", C),
    _sp("Makolągwa", "Linaria cannabina"),
    _sp("Czeczotka", "Acanthis flammea", C),
    _sp("Krzyżodziób świerkowy", "Loxia curvirostra"),
    _sp("Szczygieł", "Carduelis carduelis", C),
    _sp("Kulczyk", "Serinus serinus"),
    _sp("Czyż", "Spinus spinus", C),
    _sp("Potrzeszcz", "Emberiza calandra"),
    _sp("Głuszek", "Emberiza cia"),
    _sp("Trznadel", "Emberiza citrinella", C),
    _sp("Ortolan", "Emberiza hortulana"),
    _sp("Potrzos", "Emberiza schoeniclus"),
    # regularni goście zimowi przy karmnikach (nie gniazdują w Polsce)
    _sp("Jer", "Fringilla montifringilla", C),
    _sp("Jemiołuszka", "Bombycilla garrulus", C),
)

SPECIES: tuple[Species, ...] = (
    *_BIRDS,
    Species("other_bird", "Inny ptak", ""),
    Species("not_a_bird", "To nie ptak", ""),
)
SPECIES_BY_ID: dict[str, Species] = {s.id: s for s in SPECIES}

# Ids used before the Polish list (English names); the store migrates labels saved with them.
LEGACY_IDS: dict[str, str] = {
    "great_tit": "parus_major",
    "blue_tit": "cyanistes_caeruleus",
    "coal_tit": "periparus_ater",
    "marsh_tit": "poecile_palustris",
    "long_tailed_tit": "aegithalos_caudatus",
    "house_sparrow": "passer_domesticus",
    "tree_sparrow": "passer_montanus",
    "chaffinch": "fringilla_coelebs",
    "brambling": "fringilla_montifringilla",
    "greenfinch": "chloris_chloris",
    "goldfinch": "carduelis_carduelis",
    "siskin": "spinus_spinus",
    "hawfinch": "coccothraustes_coccothraustes",
    "bullfinch": "pyrrhula_pyrrhula",
    "yellowhammer": "emberiza_citrinella",
    "nuthatch": "sitta_europaea",
    "great_spotted_woodpecker": "dendrocopos_major",
    "blackbird": "turdus_merula",
    "fieldfare": "turdus_pilaris",
    "robin": "erithacus_rubecula",
    "collared_dove": "streptopelia_decaocto",
    "starling": "sturnus_vulgaris",
    "jay": "garrulus_glandarius",
    "magpie": "pica_pica",
}


def is_known(species_id: str) -> bool:
    return species_id in SPECIES_BY_ID


def display_name(species_id: str) -> str:
    """ "Bogatka · Parus major" (or the id itself when unknown)."""
    s = SPECIES_BY_ID.get(species_id)
    if s is None:
        return species_id
    return f"{s.name} · {s.latin}" if s.latin else s.name
