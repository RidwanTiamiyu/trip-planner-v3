"""Import first. Some setups (notably conda on Windows) set PROJ_DATA/PROJ_LIB to a folder without proj.db,
which makes rasterio/pyproj log 'Cannot find proj.db' on every elevation lookup. Dropping a variable that
points at a folder without proj.db lets both libraries fall back to the data they ship with."""
import os

for _var in ("PROJ_DATA", "PROJ_LIB"):
    _path = os.environ.get(_var)
    if _path and not any(os.path.exists(os.path.join(p, "proj.db")) for p in _path.split(os.pathsep)):
        os.environ.pop(_var)
