from dataclasses import dataclass


@dataclass(frozen=True)
class Location:
    """Provider-independent geographical coordinates in decimal degrees."""

    latitude: float
    longitude: float
    # The town or district at these coordinates, when the system could name it.
    name: str = ""
