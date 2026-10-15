"""IFC project-unit helpers. Geometry via ifcopenshell.geom is metres; raw attributes often are not."""

from __future__ import annotations

import ifcopenshell
import ifcopenshell.util.placement
import ifcopenshell.util.unit


def length_to_metres(ifc: ifcopenshell.file, value: float | None) -> float | None:
    """Convert a project-length attribute (e.g. IfcBuildingStorey.Elevation) to metres."""
    if value is None:
        return None
    scale = ifcopenshell.util.unit.calculate_unit_scale(ifc)
    return float(value) * float(scale)


def storey_elevation_metres(ifc: ifcopenshell.file, storey) -> float | None:
    """World height of an ``IfcBuildingStorey`` in metres.

    Prefer the storey's object-placement Z. ``Elevation`` is often a relative
    level mark that does **not** match geometry (LOWZONE: placement Z is
    consistently ~7.45 m above ``Elevation``), which shifts every 3D clip
    band down by multiple floors.
    """
    try:
        matrix = ifcopenshell.util.placement.get_local_placement(storey.ObjectPlacement)
        z = float(matrix[2][3])
        placed = length_to_metres(ifc, z)
        if placed is not None:
            return placed
    except Exception:
        pass
    elev = getattr(storey, "Elevation", None)
    return length_to_metres(ifc, float(elev) if elev is not None else None)
