"""
EluInstnt — business-type profiles (search phrasing + result relevance)
=======================================================================
Every map source answers a business-type search with some off-type places:
Google Maps pads "hospital" with pharmacies, diagnostic centres and animal
hospitals; "design agency" pulls in interior and fashion designers; OSM's
name regexes match "Yoga Studio" for a design agency. This module holds,
per New Pipeline type:

  maps_query    phrase typed into Google Maps ("<maps_query> in <location>")
                when it should differ from the stored business_type.
  include       category words that confirm a place IS this type. None means
                the type's categories are too varied to list (restaurants,
                tech niches), so only ``exclude`` applies.
  exclude       category words that rule a place OUT. Checked first.
  names         name words that rescue a place whose specific category does
                not confirm it ("City Hospital" filed as "Medical clinic").
  name_exclude  name words that rule a place out when it has no usable
                category (no Google detail page read, or a generic one).

Terms match at the start of a word, so stems work ("veterinar" matches
"veterinary"); terms of 3 letters or fewer must be a whole word ("pet" does
not match "petrol"). Free-text types without a profile pass through untouched.
"""

from __future__ import annotations

import logging
import re
import unicodedata
from collections import Counter
from dataclasses import dataclass
from typing import Iterable, Optional

log = logging.getLogger("eluinstnt.business_types")


def _norm(text) -> str:
    """Lowercase, accents and punctuation stripped, space-padded for matching."""
    s = unicodedata.normalize("NFKD", str(text or "").lower())
    s = "".join(ch for ch in s if not unicodedata.combining(ch))
    s = s.replace("&", " and ")
    return " " + re.sub(r"[\W_]+", " ", s).strip() + " "


def _needles(terms: Iterable[str]) -> tuple[str, ...]:
    out = []
    for term in terms:
        n = _norm(term).strip()
        if n:
            out.append(f" {n} " if len(n) <= 3 else f" {n}")
    return tuple(out)


def _hits(needles: tuple[str, ...], text: str) -> bool:
    return any(n in text for n in needles)


@dataclass(frozen=True)
class TypeProfile:
    include: Optional[tuple[str, ...]]
    exclude: tuple[str, ...]
    names: tuple[str, ...]
    name_exclude: tuple[str, ...]
    maps_query: Optional[str]


def _profile(
    *,
    include: Optional[Iterable[str]] = None,
    exclude: Iterable[str] = (),
    names: Iterable[str] = (),
    name_exclude: Iterable[str] = (),
    maps_query: Optional[str] = None,
) -> TypeProfile:
    return TypeProfile(
        include=_needles(include) if include is not None else None,
        exclude=_needles(exclude),
        names=_needles(names),
        name_exclude=_needles(name_exclude),
        maps_query=maps_query,
    )


# Categories that say nothing about the trade. A place filed under one of
# these is judged like a place with no category at all.
_GENERIC_CATEGORIES = frozenset(
    _norm(c) for c in (
        "corporate office", "company", "business", "consultant", "office",
        "service establishment", "establishment", "point of interest",
        "head office", "headquarters", "business center", "business centre",
        "professional services", "corporate campus", "local business",
    )
)

# --------------------------------------------------------------------------- #
# Shared term lists
# --------------------------------------------------------------------------- #
# Look-alikes that a "design" search drags in.
_NOT_DESIGN = (
    "interior", "fashion", "furniture", "kitchen", "bathroom", "cabinet",
    "landscap", "garden", "architect", "tailor", "boutique", "clothing",
    "bridal", "wedding", "hair", "beauty", "nail", "tattoo", "jewel",
    "florist", "print shop", "printing", "sign shop", "embroider",
    "photograph", "yoga", "dance", "fitness", "music", "recording studio",
    "school", "academy", "institute", "training", "store", "repair",
)
_DESIGN_INCLUDE = (
    "design", "advertis", "marketing", "branding", "brand consult", "creative",
    "graphic", "web", "website", "media", "animation", "video production",
    "ui", "ux", "digital agency", "public relations",
)
_DESIGN_NAMES = (
    "design", "designs", "creative", "studio", "agency", "branding", "brand",
    "digital", "media", "graphics", "pixel", "ads", "advertising", "marketing",
    "visual",
)

# Storefronts, schools and venues that tech-niche searches surface. Overture
# files many IT firms as "it_service_and_computer_repair", so only specific
# repair shops are listed here.
_TECH_EXCLUDE = (
    "store", "shop", "phone repair", "repair shop", "electronics repair",
    "appliance repair", "car repair", "auto repair", "restaurant", "cafe",
    "school", "training", "institute", "academy", "coaching", "tutor",
    "university", "college", "hotel", "salon", "printing", "wholesal",
    "supplier", "warehouse", "atm", "coworking", "mosque", "church", "temple",
    "internet service provider",
)

# Buildings and stays rather than firms. ("Housing development" is NOT one:
# Google files Dhaka developers' head offices under it.)
_NOT_A_FIRM_PROPERTY = (
    "apartment building", "apartment complex", "condominium complex",
    "housing complex", "hotel", "hostel", "guest house", "vacation home",
    "holiday home", "storage", "nursing home", "care home", "funeral",
    "school",
)

# --------------------------------------------------------------------------- #
# Profiles, keyed by the business_type value the New Pipeline screen sends
# --------------------------------------------------------------------------- #
PROFILES: dict[str, TypeProfile] = {
    # --- Tech niches ------------------------------------------------------ #
    # Google files all of these as "Software company" or similar, so the
    # category can't tell an AI firm from a web shop; we only drop the
    # storefronts and schools.
    "software company":      _profile(exclude=_TECH_EXCLUDE),
    "ai company":            _profile(exclude=_TECH_EXCLUDE),
    "generative ai company": _profile(exclude=_TECH_EXCLUDE),
    "robotics company":      _profile(exclude=_TECH_EXCLUDE),
    "defense company": _profile(exclude=_TECH_EXCLUDE + (
        "army", "military base", "military recruit", "police",
        "government office", "shooting range", "gun", "security guard",
    )),
    "fintech company": _profile(exclude=_TECH_EXCLUDE + (
        "bank", "money transfer", "currency exchange", "money order", "pawn",
        "check cashing", "insurance agency", "loan agency", "credit union",
    )),
    "proptech company": _profile(exclude=_TECH_EXCLUDE + (
        "apartment building", "apartment complex", "housing complex",
        "condominium",
    )),
    "healthtech company": _profile(exclude=_TECH_EXCLUDE + (
        "hospital", "clinic", "pharmacy", "doctor", "dentist", "dental",
        "diagnostic", "laboratory", "physiotherap", "optician",
        "medical center", "nursing", "gym",
    )),

    # --- Agencies ---------------------------------------------------------- #
    # Digital product studios are often filed as "Software company" (Oslo's
    # Tight), so that counts as design here.
    "design agency": _profile(
        include=_DESIGN_INCLUDE + ("software",), exclude=_NOT_DESIGN,
        names=_DESIGN_NAMES,
    ),
    "web design": _profile(
        include=_DESIGN_INCLUDE + (
            "software", "app develop", "internet marketing", "seo",
            "ecommerce", "e commerce", "computer consult", "it service",
            "information technology",
        ),
        exclude=_NOT_DESIGN + (
            "internet cafe", "cyber cafe", "internet service provider",
        ),
        names=_DESIGN_NAMES + ("web", "site", "tech", "soft", "solutions"),
    ),
    "marketing agency": _profile(
        include=(
            "marketing", "advertis", "seo", "media", "branding",
            "public relations", "social media", "lead generation",
            "digital agency", "promotional", "communications", "content",
        ),
        exclude=(
            "printing", "print shop", "sign shop", "supplier", "wholesal",
            "store", "school", "academy", "institute", "training",
            "multi level", "network marketing",
        ),
        names=(
            "marketing", "media", "digital", "advertis", "ads", "brand",
            "seo", "growth", "agency", "creative", "communications",
            "promotions", "pr",
        ),
    ),

    # --- Property ---------------------------------------------------------- #
    "real estate": _profile(
        maps_query="real estate company",
        include=(
            "real estate", "realtor", "realty", "estate agent", "property",
            "letting", "real estate rental", "apartment rental", "builder",
            "home builder", "housing development",
        ),
        exclude=_NOT_A_FIRM_PROPERTY + (
            "furniture", "hardware", "home goods", "home improvement",
            "car rental", "equipment rental",
        ),
        names=(
            "real estate", "realty", "realtor", "properties", "property",
            "estate", "homes", "housing", "builders", "developments",
            "land development",
        ),
        name_exclude=("hotel", "hostel"),
    ),
    "real estate agent": _profile(
        include=(
            "real estate", "realtor", "realty", "estate agent", "letting",
            "real estate rental", "apartment rental", "property",
        ),
        # Developers and builders have their own "Real Estate" type now.
        exclude=_NOT_A_FIRM_PROPERTY + (
            "developer", "builder", "construction", "housing development",
            "car rental", "equipment rental",
        ),
        names=(
            "real estate", "realty", "realtor", "properties", "property",
            "estate agent", "estates", "homes", "lettings",
        ),
    ),
    "property management": _profile(
        maps_query="property management company",
        include=(
            "property manag", "property maintenance", "building manag",
            "facility manag", "facilities manag", "estate manag", "letting",
            "real estate rental", "apartment rental", "house rental",
            "homeowners association", "condominium manag", "hoa",
        ),
        exclude=_NOT_A_FIRM_PROPERTY + (
            "car rental", "equipment rental", "tool rental", "party", "event",
            "costume", "vehicle", "truck",
        ),
        names=(
            "property management", "property managers", "property manager",
            "properties management", "property services",
            "property maintenance", "facility management",
            "facilities management", "facility services", "estate management",
            "building management", "lettings", "rentals",
        ),
    ),

    # --- Health ------------------------------------------------------------ #
    "hospital": _profile(
        include=(
            "hospital", "medical center", "medical centre", "medical college",
            "emergency room", "emergency care", "trauma center", "maternity",
            "health complex", "infirmary", "cancer center",
            "cancer treatment", "sanatorium",
        ),
        exclude=(
            "animal", "veterinar", "pet", "pharmacy", "drug store",
            "drugstore", "chemist", "diagnostic", "laboratory", "lab",
            "pathology", "blood bank", "ambulance", "medical supply",
            "medical equipment", "optician", "repair", "phone", "computer",
            "electronics", "store", "shop", "doll",
        ),
        names=(
            "hospital", "medical college", "medical center", "medical centre",
            "infirmary", "health complex",
        ),
        # Bangladesh/India phone and laptop repair shops call themselves
        # "Mobile Hospital", "Laptop Hospital", "Car Hospital".
        name_exclude=(
            "animal", "pet", "vet", "veterinar", "mobile", "phone",
            "computer", "laptop", "doll", "teddy", "watch", "plant", "shoe",
            "bag", "bike", "car",
        ),
    ),
    "dentist": _profile(
        include=(
            "dentist", "dental", "orthodont", "endodont", "periodont",
            "prosthodont", "oral surg", "oral and maxillofacial", "denture",
        ),
        exclude=("dental supply", "dental lab", "veterinar", "animal"),
        names=(
            "dental", "dentist", "dentistry", "orthodont", "smile", "teeth",
            "tooth", "endodont", "periodont",
        ),
    ),
    "chiropractor": _profile(
        include=(
            "chiropract", "spinal", "spine", "physiotherap",
            "physical therap", "osteopath", "back pain", "sports medicine",
        ),
        names=("chiro", "spine", "spinal", "posture", "physio", "osteo"),
    ),
    "veterinarian": _profile(
        include=(
            "veterinar", "animal hospital", "animal clinic", "vet",
            "pet clinic", "pet hospital", "animal health",
        ),
        exclude=(
            "pet store", "pet supply", "pet shop", "pet groom", "dog groom",
            "kennel", "boarding", "pet sitter", "dog trainer",
            "animal shelter", "zoo", "farm",
        ),
        names=(
            "vet", "vets", "veterinar", "animal", "pet clinic", "pet hospital",
            "pet care", "paws",
        ),
    ),

    # --- Travel & immigration ---------------------------------------------- #
    "tourism": _profile(
        maps_query="travel agency",
        include=(
            "travel agen", "travel", "tour", "tourism", "safari", "excursion",
            "trek", "cruise agen", "holiday", "vacation", "ticket agen",
            "airline ticket", "hajj", "umrah", "pilgrim", "sightseeing",
            "adventure",
        ),
        # Places to visit and stay, rather than firms that sell trips.
        exclude=(
            "tourist attraction", "tourist information", "visitor center",
            "hotel", "motel", "resort", "hostel", "guest house", "lodging",
            "inn", "bed and breakfast", "vacation home", "holiday home",
            "holiday apartment", "cottage", "campground", "museum",
            "historical", "landmark", "monument", "park", "beach", "lake",
            "garden", "zoo", "aquarium", "temple", "mosque", "church",
            "shrine", "restaurant", "cafe", "airport", "bus station",
            "train station", "railway", "bus stop", "lounge", "duty free",
            "store", "clinic", "embassy", "consulate", "car rental", "taxi",
        ),
        names=(
            "travel", "tour", "holiday", "trip", "voyage", "safari",
            "expedition", "journey", "excursion", "vacation", "trek", "hajj",
            "umrah",
        ),
        name_exclude=("hotel", "resort", "motel", "hostel", "museum"),
    ),
    "immigration consultant": _profile(
        include=(
            "immigration", "visa", "naturalization", "migration",
            "citizenship", "work permit", "emigration", "residency",
        ),
        exclude=("embassy", "consulate", "high commission", "police", "airport"),
        names=(
            "immigration", "immigrant", "visa", "migration", "migrate",
            "citizenship", "emigration", "naturalization", "residency",
        ),
    ),

    # --- Professional services --------------------------------------------- #
    "lawyer": _profile(
        include=(
            "lawyer", "attorney", "law firm", "legal", "solicitor", "barrister",
            "notary", "advocate", "paralegal", "law office", "litigation",
        ),
        exclude=(
            "law school", "police", "court", "government office", "prison",
            "jail",
        ),
        names=(
            "law", "legal", "attorney", "lawyer", "solicitor", "advocate",
            "chambers", "litigation", "barrister", "notary", "esq",
        ),
    ),
    "accountant": _profile(
        include=("account", "bookkeep", "tax", "cpa", "audit", "payroll", "chartered"),
        exclude=("bank", "atm", "government"),
        names=(
            "account", "cpa", "tax", "taxes", "bookkeep", "audit", "chartered",
            "payroll", "ledger",
        ),
    ),
    "insurance agent": _profile(
        include=("insurance", "insurer", "underwrit", "takaful"),
        exclude=("government", "bank"),
        names=("insurance", "assurance", "insure", "takaful", "underwrit"),
    ),
    "financial advisor": _profile(
        include=(
            "financial", "investment", "wealth", "retirement",
            "asset management", "stock broker", "brokerage", "fund manag",
            "portfolio",
        ),
        exclude=(
            "bank", "atm", "pawn", "check cashing", "money transfer",
            "currency exchange", "loan", "mortgage", "insurance", "credit union",
        ),
        names=(
            "financial", "finance", "wealth", "invest", "capital", "advisors",
            "advisers", "advisory", "planning", "asset", "retirement",
            "portfolio",
        ),
    ),

    # --- Trades ------------------------------------------------------------- #
    "plumber": _profile(
        include=(
            "plumb", "drain", "septic", "sewer", "water heater", "boiler",
            "gas install", "gas engineer", "pipe", "leak detection",
            "water damage", "backflow", "bathroom remodel",
        ),
        exclude=("supply", "supplier", "store", "wholesal", "hardware"),
        names=("plumb", "drain", "rooter", "pipe", "sewer", "septic", "boiler", "leak"),
    ),
    "electrician": _profile(
        include=(
            "electric", "lighting", "solar", "generator", "ev charg", "wiring",
        ),
        exclude=(
            "supply", "supplier", "store", "wholesal", "electronics",
            "utility", "power plant", "power station", "substation",
            "appliance",
        ),
        names=("electric", "electrician", "wiring", "sparky", "rewire"),
    ),
    "auto repair": _profile(
        include=(
            "auto repair", "car repair", "mechanic", "auto", "car service",
            "garage", "tire", "tyre", "brake", "transmission", "body shop",
            "oil change", "smog", "muffler", "wheel alignment",
            "motorcycle repair", "car detailing", "radiator", "engine",
        ),
        exclude=(
            "auto parts", "parts store", "car dealer", "dealer", "used car",
            "car rental", "car wash", "gas station", "petrol", "fuel",
            "insurance", "driving school", "car accessories", "parking",
            "showroom",
        ),
        names=(
            "auto", "motor", "garage", "mechanic", "repair", "tyre", "tire",
            "car care", "service center", "workshop", "body shop", "collision",
        ),
    ),
    "landscaper": _profile(
        include=(
            "landscap", "garden", "lawn", "tree service", "arborist",
            "irrigation", "yard", "hardscap", "turf", "sod",
        ),
        exclude=(
            "botanical", "park", "tourist attraction", "public garden",
            "beer garden", "community garden", "restaurant", "wedding venue",
            "event venue",
        ),
        names=(
            "landscap", "garden", "lawn", "tree", "yard", "outdoor", "turf",
            "nursery",
        ),
    ),
    "roofing": _profile(
        include=("roof", "gutter", "skylight", "waterproof"),
        exclude=("supply", "supplier", "store", "wholesal"),
        names=("roof", "gutter"),
    ),
    "hvac": _profile(
        include=(
            "hvac", "heating", "air condition", "cooling", "ventilation",
            "furnace", "boiler", "heat pump", "refrigeration", "duct",
        ),
        exclude=("supply", "supplier", "store", "wholesal", "appliance"),
        names=(
            "hvac", "heating", "cooling", "air", "aircon", "refrigeration",
            "climate", "furnace", "boiler", "ac",
        ),
    ),
    "cleaning service": _profile(
        include=(
            "clean", "janitor", "maid", "housekeep", "carpet", "laundry",
            "pressure wash", "sanitiz", "disinfect",
        ),
        exclude=("supply", "supplier", "store", "car wash", "wholesal"),
        names=(
            "clean", "maid", "janitor", "sparkle", "shine", "hygiene", "sanit",
            "housekeep",
        ),
    ),
    "pest control": _profile(
        include=(
            "pest", "exterminat", "termite", "fumigat", "rodent", "bed bug",
            "wildlife removal", "mosquito", "bee removal",
        ),
        exclude=("supply", "supplier", "store", "garden center"),
        names=("pest", "termite", "bug", "bugs", "exterminat", "fumigat", "rodent", "mosquito"),
    ),

    # --- Food, beauty, fitness, retail ------------------------------------ #
    # Restaurant categories are endless ("Sylheti restaurant", "Bistro",
    # "Kebab shop"), so only non-restaurants are dropped.
    "restaurant": _profile(
        exclude=(
            "grocery", "supermarket", "convenience store", "wholesal",
            "supplier", "food bank", "food products", "hotel", "lodging",
            "liquor store", "gas station",
        ),
    ),
    "bakery": _profile(
        include=(
            "bakery", "baker", "cake", "pastry", "patisserie", "bread",
            "dessert", "donut", "doughnut", "cupcake", "confection", "sweet",
        ),
        exclude=("supply", "supplier", "wholesal"),
        names=(
            "bake", "cake", "pastry", "patisserie", "bread", "sweet", "donut",
            "oven", "boulangerie", "confection",
        ),
    ),
    "coffee shop": _profile(
        include=("coffee", "cafe", "espresso", "tea house", "tea room", "bubble tea"),
        exclude=(
            "internet cafe", "cyber cafe", "wholesal", "supplier", "vending",
            "coffee machine",
        ),
        names=(
            "coffee", "cafe", "espresso", "brew", "roast", "bean", "barista",
            "kaffe", "caffe",
        ),
    ),
    "gym": _profile(
        include=(
            "gym", "fitness", "crossfit", "boxing", "kickboxing",
            "martial arts", "yoga", "pilates", "health club",
            "personal trainer", "bodybuilding", "athletic club",
            "sports club", "aerobics", "muay thai",
        ),
        exclude=(
            "equipment", "sporting goods", "store", "supplement", "nutrition",
            "snooker", "pool hall", "billiard", "bowling", "golf", "stadium",
        ),
        names=(
            "gym", "fitness", "crossfit", "fit", "health club", "boxing",
            "yoga", "pilates", "strength", "muscle", "athletic",
        ),
    ),
    "hair salon": _profile(
        include=("hair", "salon", "barber", "beauty", "stylist", "blow dry"),
        exclude=(
            "supply", "supplier", "store", "school", "academy", "nail",
            "tanning", "tattoo", "pet groom", "dog groom", "massage", "spa",
            "wig",
        ),
        names=(
            "hair", "salon", "barber", "cuts", "stylist", "styling", "beauty",
            "coiffure",
        ),
    ),
    "spa": _profile(
        include=(
            "spa", "massage", "wellness", "sauna", "facial", "hammam",
            "bath house", "beauty",
        ),
        exclude=(
            "hot tub", "pool", "supply", "supplier", "store", "hotel",
            "resort", "school",
        ),
        names=("spa", "massage", "wellness", "sauna", "hammam", "retreat", "relax"),
    ),
    "photographer": _profile(
        include=(
            "photograph", "photo", "video", "film", "portrait",
            "cinematograph", "drone",
        ),
        exclude=(
            "photocopy", "print", "camera store", "camera shop", "store",
            "electronics", "stationery", "school", "academy",
        ),
        names=(
            "photo", "studio", "films", "pictures", "lens", "shots", "imagery",
            "visuals", "cinema", "captures", "portraits",
        ),
    ),
    "florist": _profile(
        include=("florist", "flower", "floral", "bouquet"),
        exclude=("funeral", "cemetery"),
        names=(
            "flower", "floral", "florist", "bloom", "blossom", "petal",
            "bouquet", "rose", "roses",
        ),
    ),
}


def _key(business_type: str) -> str:
    return (business_type or "").strip().lower()


def maps_query(business_type: str) -> str:
    """The phrase to search Google Maps with for this business type."""
    profile = PROFILES.get(_key(business_type))
    if profile and profile.maps_query:
        return profile.maps_query
    return (business_type or "").strip()


# OSM tags that name what a place is (values like "estate_agent", "hospital").
_OSM_KIND_KEYS = (
    "amenity", "shop", "office", "craft", "healthcare", "leisure", "tourism",
    "sport", "consulting",
)


def _category_of(biz) -> tuple[str, bool]:
    """(normalized category text, whether it is specific enough to trust).

    Google / Overture categories are trusted unless generic ("Corporate
    office") or not in English. OSM tag values only feed the exclude check:
    the tag filter already chose them, in a vocabulary our lists don't use.
    """
    tags = getattr(biz, "raw_tags", None) or {}
    for key in ("gmaps_category", "overture_category"):
        if tags.get(key):
            text = _norm(tags[key])
            trusted = text not in _GENERIC_CATEGORIES and bool(re.search(r"[a-z]", text))
            return text, trusted
    if getattr(biz, "osm_type", "") in ("node", "way", "relation"):
        return _norm(" ".join(str(tags[k]) for k in _OSM_KIND_KEYS if tags.get(k))), False
    return " ", False


def is_relevant(business_type: str, biz) -> bool:
    """Whether a scraped business really is the type that was searched."""
    profile = PROFILES.get(_key(business_type))
    if profile is None:
        return True
    category, trusted = _category_of(biz)
    name = _norm(getattr(biz, "name", ""))
    if _hits(profile.exclude, category):
        return False
    if trusted:
        if profile.include is None or _hits(profile.include, category):
            return True
        return _hits(profile.names, name) and not _hits(profile.name_exclude, name)
    return not _hits(profile.name_exclude, name)


def filter_relevant(business_type: str, businesses: list) -> tuple[list, int]:
    """Drop off-type businesses. Returns (kept, number dropped)."""
    if _key(business_type) not in PROFILES:
        return businesses, 0
    kept, dropped = [], Counter()
    for b in businesses:
        if is_relevant(business_type, b):
            kept.append(b)
        else:
            dropped[_category_of(b)[0].strip() or "(no category)"] += 1
    n = sum(dropped.values())
    if n:
        log.info(
            "[business_types] %s: dropped %d off-type of %d (%s)",
            business_type, n, len(businesses),
            ", ".join(f"{c} ×{k}" for c, k in dropped.most_common(8)),
        )
    return kept, n
