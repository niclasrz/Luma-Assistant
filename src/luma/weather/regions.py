"""States and provinces that Open-Meteo's place search does not know.

Open-Meteo resolves towns, islands and countries, but not first-level regions: "Pennsylvania"
only finds a hamlet in Alabama and "Pennsylvania Avenue SE". A request for one of these regions
is answered for its capital, and the answer says so.

Names shared with a major city or a country (New York, Washington, Georgia, Victoria, Quebec,
city-states such as Berlin) are left out, so they keep resolving to that city or country.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from unicodedata import normalize


@dataclass(frozen=True)
class Region:
    english: str
    german: str
    country_code: str
    # The capital in Open-Meteo's English spelling, and the admin1 that tells it apart where needed.
    capital: str
    admin1: str = ""

    def name(self, *, german: bool) -> str:
        return self.german if german else self.english

    def country(self, *, german: bool) -> str:
        return _COUNTRIES[self.country_code][1 if german else 0]

    @property
    def kind(self) -> str:
        return _COUNTRIES[self.country_code][2]


# English name, German name, description of a region there.
_COUNTRIES = {
    "US": ("United States", "Vereinigte Staaten", "a US state"),
    "CA": ("Canada", "Kanada", "a Canadian province"),
    "AU": ("Australia", "Australien", "an Australian state"),
    "DE": ("Germany", "Deutschland", "a German state"),
    "AT": ("Austria", "Österreich", "an Austrian state"),
    "IT": ("Italy", "Italien", "an Italian region"),
    "GB": ("United Kingdom", "Vereinigtes Königreich", "part of the United Kingdom"),
}

_US_CAPITALS = {
    "Alabama": "Montgomery", "Alaska": "Juneau", "Arizona": "Phoenix", "Arkansas": "Little Rock",
    "California": "Sacramento", "Colorado": "Denver", "Connecticut": "Hartford", "Delaware": "Dover",
    "Florida": "Tallahassee", "Hawaii": "Honolulu", "Idaho": "Boise", "Illinois": "Springfield",
    "Indiana": "Indianapolis", "Iowa": "Des Moines", "Kansas": "Topeka", "Kentucky": "Frankfort",
    "Louisiana": "Baton Rouge", "Maine": "Augusta", "Maryland": "Annapolis", "Massachusetts": "Boston",
    "Michigan": "Lansing", "Minnesota": "Saint Paul", "Mississippi": "Jackson", "Missouri": "Jefferson City",
    "Montana": "Helena", "Nebraska": "Lincoln", "Nevada": "Carson City", "New Hampshire": "Concord",
    "New Jersey": "Trenton", "New Mexico": "Santa Fe", "North Carolina": "Raleigh", "North Dakota": "Bismarck",
    "Ohio": "Columbus", "Oklahoma": "Oklahoma City", "Oregon": "Salem", "Pennsylvania": "Harrisburg",
    "Rhode Island": "Providence", "South Carolina": "Columbia", "South Dakota": "Pierre",
    "Tennessee": "Nashville", "Texas": "Austin", "Utah": "Salt Lake City", "Vermont": "Montpelier",
    "Virginia": "Richmond", "West Virginia": "Charleston", "Wisconsin": "Madison", "Wyoming": "Cheyenne",
}
_GERMAN_US_NAMES = {
    "California": "Kalifornien", "Florida": "Florida", "Hawaii": "Hawaii", "North Carolina": "North Carolina",
    "Pennsylvania": "Pennsylvania", "South Carolina": "South Carolina",
}

# English name, German name, capital, other names people use.
_OTHER: tuple[tuple[str, str, str, str, tuple[str, ...]], ...] = (
    ("CA", "Ontario", "Ontario", "Toronto", ()),
    ("CA", "British Columbia", "British Columbia", "Victoria", ("Britisch-Kolumbien",)),
    ("CA", "Alberta", "Alberta", "Edmonton", ()),
    ("CA", "Manitoba", "Manitoba", "Winnipeg", ()),
    ("CA", "Saskatchewan", "Saskatchewan", "Regina", ()),
    ("CA", "Nova Scotia", "Nova Scotia", "Halifax", ("Neuschottland",)),
    ("CA", "New Brunswick", "New Brunswick", "Fredericton", ("Neubraunschweig",)),
    ("CA", "Prince Edward Island", "Prince Edward Island", "Charlottetown", ()),
    ("CA", "Newfoundland and Labrador", "Neufundland und Labrador", "St. John's", ()),
    ("AU", "New South Wales", "New South Wales", "Sydney", ("Neusüdwales",)),
    ("AU", "Queensland", "Queensland", "Brisbane", ()),
    ("AU", "Western Australia", "Western Australia", "Perth", ("Westaustralien",)),
    ("AU", "South Australia", "South Australia", "Adelaide", ("Südaustralien",)),
    ("DE", "Bavaria", "Bayern", "Munich", ()),
    ("DE", "Baden-Württemberg", "Baden-Württemberg", "Stuttgart", ()),
    ("DE", "North Rhine-Westphalia", "Nordrhein-Westfalen", "Düsseldorf", ("NRW",)),
    ("DE", "Hesse", "Hessen", "Wiesbaden", ()),
    ("DE", "Lower Saxony", "Niedersachsen", "Hanover", ()),
    ("DE", "Saxony", "Sachsen", "Dresden", ()),
    ("DE", "Saxony-Anhalt", "Sachsen-Anhalt", "Magdeburg", ()),
    ("DE", "Thuringia", "Thüringen", "Erfurt", ()),
    ("DE", "Brandenburg", "Brandenburg", "Potsdam", ()),
    ("DE", "Rhineland-Palatinate", "Rheinland-Pfalz", "Mainz", ()),
    ("DE", "Saarland", "Saarland", "Saarbrücken", ()),
    ("DE", "Schleswig-Holstein", "Schleswig-Holstein", "Kiel", ()),
    ("DE", "Mecklenburg-Western Pomerania", "Mecklenburg-Vorpommern", "Schwerin", ()),
    ("AT", "Tyrol", "Tirol", "Innsbruck", ()),
    ("AT", "Styria", "Steiermark", "Graz", ()),
    ("AT", "Carinthia", "Kärnten", "Klagenfurt", ()),
    ("AT", "Vorarlberg", "Vorarlberg", "Bregenz", ()),
    ("AT", "Upper Austria", "Oberösterreich", "Linz", ()),
    ("AT", "Lower Austria", "Niederösterreich", "Sankt Pölten", ()),
    ("AT", "Burgenland", "Burgenland", "Eisenstadt", ()),
    ("IT", "Tuscany", "Toskana", "Florence", ("Toscana",)),
    ("IT", "Lombardy", "Lombardei", "Milan", ("Lombardia",)),
    ("IT", "Lazio", "Latium", "Rome", ()),
    ("IT", "Veneto", "Venetien", "Venice", ()),
    ("IT", "Piedmont", "Piemont", "Turin", ("Piemonte",)),
    ("IT", "Campania", "Kampanien", "Naples", ()),
    ("IT", "Apulia", "Apulien", "Bari", ("Puglia",)),
    ("IT", "Liguria", "Ligurien", "Genoa", ()),
    ("IT", "Emilia-Romagna", "Emilia-Romagna", "Bologna", ()),
    ("IT", "Calabria", "Kalabrien", "Catanzaro", ()),
    ("IT", "South Tyrol", "Südtirol", "Bolzano", ("Alto Adige",)),
    ("GB", "Scotland", "Schottland", "Edinburgh", ()),
    ("GB", "Wales", "Wales", "Cardiff", ()),
    ("GB", "Northern Ireland", "Nordirland", "Belfast", ()),
)


def key(value: str) -> str:
    return "".join(char for char in normalize("NFKD", value.casefold()) if char.isalnum())


def _index() -> dict[str, Region]:
    regions: dict[str, Region] = {}
    for state, capital in _US_CAPITALS.items():
        found = Region(state, _GERMAN_US_NAMES.get(state, state), "US", capital, admin1=state)
        regions[key(state)] = regions[key(found.german)] = found
    for country_code, english, german, capital, aliases in _OTHER:
        found = Region(english, german, country_code, capital)
        for name in (english, german, *aliases):
            regions[key(name)] = found
    return regions


_REGIONS = _index()


def region(name: str, qualifiers: Sequence[str] = ()) -> Region | None:
    """The state or province called `name`, when every qualifier names its country."""
    found = _REGIONS.get(key(name))
    if found is None:
        return None
    english, german, _ = _COUNTRIES[found.country_code]
    country = {found.country_code.casefold(), key(english), key(german)}
    if found.country_code == "US":
        country |= {"usa", "unitedstatesofamerica", "america"}
    if found.country_code == "GB":
        country |= {"uk", "greatbritain", "britain"}
    return found if all(key(part) in country for part in qualifiers) else None
