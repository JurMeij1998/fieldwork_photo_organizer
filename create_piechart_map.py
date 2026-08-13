#!/usr/bin/env python3
"""
create_piechart_map.py  --  Pinna nobilis survey map, Amvrakikos Gulf (Greece)
==============================================================================

Draws a publication-style map of the Amvrakikos Gulf with, at every surveyed
site:

  * a PIE CHART showing the proportion of  Adults_alive / Juveniles_alive /
    Recent_dead  -- the pie AREA is proportional to the number of Pinna found,
    so a site with many individuals gets a big pie and a site with few gets a
    small one;
  * an X symbol where a survey was done but NO Pinna were found (Total == 0).

It also adds a legend (categories + pie-size key + the X symbol), a metric
scale bar, a north arrow and a small locator inset of Greece.

INPUT
-----
A table with (at least) these columns -- exactly the ones in your `site_summary`
tibble:

    SITE, Lon, Lat, Adults_alive, Juveniles_alive, Recent_dead, Total

`Total` is optional: if it is missing (or blank) it is recomputed as
Adults_alive + Juveniles_alive + Recent_dead. Extra columns (DATE, DEPTH_MIN,
DEPTH_MAX, Alive, ...) are ignored. Column names are matched case-insensitively.

Export it from R with:

    write.csv(site_summary, "site_summary.csv", row.names = FALSE)

USAGE
-----
    python create_piechart_map.py                        # reads site_summary.csv
    python create_piechart_map.py -i mydata.csv -o map.png
    python create_piechart_map.py --demo                 # synthetic data, layout preview
    python create_piechart_map.py --basemap osm          # OpenStreetMap tiles instead
    python create_piechart_map.py --help                 # all options

REQUIREMENTS
------------
Python 3, pandas, matplotlib, cartopy (+ numpy). Missing packages are offered
for automatic installation on first run. The first run also downloads the GSHHG
coastline (~150 MB, cached by cartopy afterwards) unless you pick another
--basemap; the tile basemaps (--basemap osm / esri-imagery) additionally need
scipy.

LAYOUT
------
The map fills the whole frame. The legend, the pie-size key, the north arrow and
the locator inset of Greece are drawn ON the map, stacked down its eastern edge
and sharing one right-hand border; the fitted extent is widened eastwards so that
strip is empty map and no site can end up underneath them. The scale bar sits in
the south-west corner. --right-band sets how wide that strip is (default: sized
from the legend), and --legend-outside moves the four into a panel beside the map
instead.

OVERLAPPING SITES AND NAMES
---------------------------
Every site claims a box covering its pie (or x) AND the name under it. Boxes that
would overlap -- or that would fall on the scale bar, the legend or the inset --
are pushed apart automatically, so neither the pies nor the names collide, and
each displaced site keeps a black leader line back to a dot at its true position.
Turn it off with --no-separate; loosen or tighten it with --separation-pad and
--separation-reach; force one particular site somewhere with SITE_OFFSETS.

TWEAKING THE FIGURE
-------------------
Everything else you are likely to want to change lives in the CONFIG block just
below: colours, pie sizes, label offsets, and the width of the strip reserved for
the legend (RIGHT_BAND_FRAC).
"""

from __future__ import annotations

import argparse
import importlib
import importlib.util
import math
import subprocess
import sys
from pathlib import Path

# ---------------------------------------------------------------------------
# CONFIG -- edit these
# ---------------------------------------------------------------------------

DEFAULT_INPUT = "site_summary.csv"
DEFAULT_OUTPUT = "amvrakikos_pinna_map.png"

# The three pie slices, in drawing order (clockwise from 12 o'clock).
# Colours sampled from the published Amvrakikos figure (ArcMap standard palette:
# Fir Green / Medium Apple / Electron Gold).
CATEGORIES = [
    ("Adults_alive", "Alive adults", "#267300"),        # dark green
    ("Juveniles_alive", "Alive juveniles", "#55ff00"),  # bright green
    ("Recent_dead", "Recently dead", "#ffaa00"),        # orange
]
# Note: bright green vs orange separate poorly under deuteranopia (dE 6.7), so
# the white slice gaps and the legend labels are doing real work here. If you
# ever need a colour-blind-safe version, "#1baf7a"/"#2a78d6"/"#d03b3b" clears
# every gate (worst pair dE 9.9).

SEA_COLOR = "#bfe7ff"      # Apatite Blue
LAND_COLOR = "#ffebaf"     # Sahara Sand
COAST_COLOR = "#8a8377"
INK = "#0b0b0b"
MUTED = "#52514e"

WEDGE_EDGE_COLOR = "white"    # 2 px surface gap between slices
WEDGE_EDGE_WIDTH = 0.8
PIE_RING_COLOR = "#3b3a37"    # thin dark ring around the whole pie
PIE_RING_WIDTH = 0.7

# Pie size. The largest site gets a radius of PIE_MAX_FRAC * (map width);
# radius scales with sqrt(n) so that AREA is proportional to the count.
PIE_MAX_FRAC = 0.030
PIE_MIN_FRAC = 0.006          # floor, so n = 1 stays visible

NO_PINNA_MARKER_SIZE = 7.0
NO_PINNA_COLOR = "#2b2b2b"

SITE_LABEL_SIZE = 6.5
SITE_LABEL_COLOR = INK

# Nudge an individual site label, in points: {"SITE NAME": (dx, dy)}
LABEL_OFFSETS: dict[str, tuple[float, float]] = {
    # "AKTIO": (12, -4),
}

# Move a whole symbol away from its true position (in kilometres). Overlapping
# symbols are pulled apart automatically (see below); use this to force a
# particular site somewhere specific -- it is applied first, and the automatic
# pass then works from there.
SITE_OFFSETS: dict[str, tuple[float, float]] = {
    # "AKTIO": (-3.0, 1.5),
}

# Automatic separation of overlapping symbols. Displaced symbols keep a black
# leader line back to a dot at their true position.
# Each site is kept clear as a box around its symbol AND its label, so names
# cannot overlap each other either.
AUTO_SEPARATE = True
SEPARATION_PAD_PT = 3.0       # extra clear space between two sites, in points
SEPARATION_ITERATIONS = 400
SEPARATION_MAX_SHIFT_FRAC = 0.12   # cap on displacement, as a fraction of map width
LEADER_COLOR = "#000000"
LEADER_WIDTH = 0.7

# Map extent [lon_min, lon_max, lat_min, lat_max]; None = fit to the data.
MAP_EXTENT: list[float] | None = None
EXTENT_PAD_FRAC = 0.10        # padding around the data when fitting
# The legend, size key and locator inset are drawn INSIDE the map, stacked
# against its eastern edge, and the fitted extent is widened eastwards so that
# the strip they occupy is empty map -- no site can end up under them. The strip
# is sized from the furniture itself; set RIGHT_BAND_FRAC (a fraction of the map
# width) to override, or pass --legend-outside to move the three into a panel
# beside the map instead.
RIGHT_BAND_FRAC: float | None = None
INSET_WIDTH_IN = 1.7

FIG_WIDTH_IN = 10.0
FIG_HEIGHT_IN = None          # None = fit the figure height to the map aspect
DPI = 300
AXES_RECT = (0.06, 0.06, 0.90, 0.86)   # left, bottom, width, height (figure fractions)

TITLE = "Pinna nobilis survey - Amvrakikos Gulf, Greece"
SHOW_INSET = True             # small locator map of Greece
SHOW_TITLE = True

# NOAA's GSHHG path returns 404/503; this mirror is the maintained one.
GSHHG_URL = "https://www.soest.hawaii.edu/pwessel/gshhg/gshhg-shp-2.3.7.zip"

REQUIRED_PACKAGES = {
    "pandas": "pandas",
    "numpy": "numpy",
    "matplotlib": "matplotlib",
    "cartopy": "cartopy",
}

# ---------------------------------------------------------------------------
# Dependency bootstrap
# ---------------------------------------------------------------------------


def ensure_packages(assume_yes: bool = False) -> None:
    """Import-check every requirement and offer to pip-install what is missing."""
    missing = []
    for module, package in REQUIRED_PACKAGES.items():
        try:
            importlib.import_module(module)
        except ImportError:
            missing.append(package)

    if not missing:
        return

    print("Missing required package(s): " + ", ".join(missing))
    if not assume_yes:
        answer = input("Install them now with pip? [y/N] ").strip().lower()
        if answer not in ("y", "yes"):
            sys.exit("Cannot continue without: " + ", ".join(missing))

    cmd = [sys.executable, "-m", "pip", "install", *missing]
    print("Running:", " ".join(cmd))
    result = subprocess.run(cmd)
    if result.returncode != 0:
        sys.exit("pip install failed -- please install manually: " + " ".join(missing))

    for module in REQUIRED_PACKAGES:
        importlib.import_module(module)


# ---------------------------------------------------------------------------
# Data
# ---------------------------------------------------------------------------

COLUMN_ALIASES = {
    "site": "SITE",
    "site_name": "SITE",
    "lon": "Lon",
    "long": "Lon",
    "longitude": "Lon",
    "lat": "Lat",
    "latitude": "Lat",
    "adults_alive": "Adults_alive",
    "alive_adult": "Adults_alive",
    "alive_adults": "Adults_alive",
    "juveniles_alive": "Juveniles_alive",
    "alive_juvenile": "Juveniles_alive",
    "alive_juveniles": "Juveniles_alive",
    "recent_dead": "Recent_dead",
    "recently_dead": "Recent_dead",
    "total": "Total",
}


def load_data(path: Path):
    """Read the site summary table and return a tidy DataFrame."""
    import pandas as pd

    if not path.exists():
        sys.exit(
            f"Input file not found: {path}\n"
            "Export it from R with:  write.csv(site_summary, "
            f'"{path.name}", row.names = FALSE)\n'
            "or run this script with --demo to preview the layout."
        )

    if path.suffix.lower() in (".xlsx", ".xls"):
        df = pd.read_excel(path)
    else:
        df = pd.read_csv(path)

    return tidy_data(df)


def tidy_data(df):
    """Normalise column names, coerce types, validate."""
    import pandas as pd

    renames = {}
    for col in df.columns:
        key = str(col).strip().lower().replace(" ", "_").replace(".", "_")
        if key in COLUMN_ALIASES:
            renames[col] = COLUMN_ALIASES[key]
    df = df.rename(columns=renames)

    needed = ["SITE", "Lon", "Lat", "Adults_alive", "Juveniles_alive", "Recent_dead"]
    missing = [c for c in needed if c not in df.columns]
    if missing:
        sys.exit(
            "Input table is missing column(s): "
            + ", ".join(missing)
            + "\nFound: "
            + ", ".join(map(str, df.columns))
        )

    df = df.copy()
    df["SITE"] = df["SITE"].astype(str).str.strip()
    for col in ["Lon", "Lat"]:
        df[col] = pd.to_numeric(df[col], errors="coerce")
    for col in ["Adults_alive", "Juveniles_alive", "Recent_dead"]:
        df[col] = pd.to_numeric(df[col], errors="coerce").fillna(0)

    counts = df[["Adults_alive", "Juveniles_alive", "Recent_dead"]].sum(axis=1)
    if "Total" in df.columns:
        df["Total"] = pd.to_numeric(df["Total"], errors="coerce")
        df["Total"] = df["Total"].fillna(counts)
        mismatch = df.loc[(df["Total"] - counts).abs() > 1e-9, "SITE"].tolist()
        if mismatch:
            print(
                "Note: Total != Adults + Juveniles + Recent_dead at "
                f"{len(mismatch)} site(s): {', '.join(mismatch)}. "
                "The pie slices use the three category columns; pie SIZE uses "
                "their sum."
            )
    df["Total"] = counts

    dropped = df["Lon"].isna() | df["Lat"].isna()
    if dropped.any():
        print(
            f"Skipping {int(dropped.sum())} site(s) without coordinates: "
            + ", ".join(df.loc[dropped, "SITE"].tolist())
        )
        df = df.loc[~dropped]

    if df.empty:
        sys.exit("No sites with usable coordinates.")

    return df.reset_index(drop=True)


def demo_data():
    """Synthetic stand-in so the layout can be previewed without real data."""
    import numpy as np
    import pandas as pd

    rng = np.random.default_rng(7)
    lons = rng.uniform(20.75, 21.15, 35)
    lats = rng.uniform(38.85, 39.05, 35)
    adults = rng.poisson(6, 35)
    juveniles = rng.poisson(4, 35)
    dead = rng.poisson(2, 35)
    empty = rng.random(35) < 0.25
    adults[empty] = juveniles[empty] = dead[empty] = 0
    return tidy_data(
        pd.DataFrame(
            {
                "SITE": [f"DEMO {i + 1:02d}" for i in range(35)],
                "Lon": lons,
                "Lat": lats,
                "Adults_alive": adults,
                "Juveniles_alive": juveniles,
                "Recent_dead": dead,
            }
        )
    )


# ---------------------------------------------------------------------------
# Map helpers
# ---------------------------------------------------------------------------


def utm_zone(lon: float) -> int:
    return int((lon + 180.0) // 6.0) + 1


def projected_span(proj, geo, extent) -> tuple[float, float]:
    """Width and height of the extent in projected metres (boundary-sampled)."""
    import numpy as np

    lons = np.linspace(extent[0], extent[1], 25)
    lats = np.linspace(extent[2], extent[3], 25)
    edge_lon = np.concatenate([lons, lons, np.full(25, extent[0]), np.full(25, extent[1])])
    edge_lat = np.concatenate([np.full(25, extent[2]), np.full(25, extent[3]), lats, lats])
    pts = proj.transform_points(geo, edge_lon, edge_lat)
    return float(np.ptp(pts[:, 0])), float(np.ptp(pts[:, 1]))


def data_extent(df, pad_frac: float, west_frac: float = 0.0,
                east_frac: float = 0.0) -> list[float]:
    """Fit the extent to the sites, then widen it so that `west_frac` and
    `east_frac` of the *plotted* map width are empty bands on either side -- room
    for the legend on the west and the locator inset on the east, without either
    of them covering a site."""
    lon_min, lon_max = df["Lon"].min(), df["Lon"].max()
    lat_min, lat_max = df["Lat"].min(), df["Lat"].max()
    lon_pad = max((lon_max - lon_min) * pad_frac, 0.02)
    lat_pad = max((lat_max - lat_min) * pad_frac, 0.02)

    data_span = (lon_max + lon_pad) - (lon_min - lon_pad)
    remainder = max(1.0 - west_frac - east_frac, 0.25)
    return [
        lon_min - lon_pad - data_span * west_frac / remainder,
        lon_max + lon_pad + data_span * east_frac / remainder,
        lat_min - lat_pad,
        lat_max + lat_pad,
    ]


def furniture_metrics(args, steps):
    """Size of the legend and the size key, in points.

    The legend is measured for real on a throwaway figure -- its size is set by
    its text in points and does not depend on the map at all -- and the size key
    is derived from the same point-based recipe the key itself draws with.
    """
    import matplotlib.pyplot as plt

    scratch = plt.figure(figsize=(args.width, 6.0), dpi=100)
    scratch_ax = scratch.add_axes([0.05, 0.05, 0.9, 0.9])
    legend = add_legend(scratch_ax)
    scratch.canvas.draw()
    bbox = legend.get_window_extent()
    to_points = 72.0 / scratch.dpi
    legend_w_pt = bbox.width * to_points
    legend_h_pt = bbox.height * to_points
    plt.close(scratch)

    # Widest pie the key has to show, in points: PIE_MAX_FRAC of the map width.
    r_big_pt = PIE_MAX_FRAC * args.pie_scale * args.width * 0.9 * 72.0
    digits = max(len(str(n)) for n in steps)
    key_w_pt = 14.0 + 2.0 * r_big_pt + 9.0 + (8.0 + 6.0 * digits)
    key_h_pt = 14.0 + 2.0 * r_big_pt + 16.0

    return {
        "legend_w": legend_w_pt,
        "legend_h": legend_h_pt,
        "key_w": key_w_pt,
        "key_h": key_h_pt,
        "panel_w": max(legend_w_pt, key_w_pt),
        "stack_h": legend_h_pt + key_h_pt + 30.0,
    }


def use_gshhg_mirror() -> None:
    """NOAA retired its GSHHG download path (404/503); point cartopy at the
    maintained SOEST/Hawaii mirror instead. Cartopy's own NOAA URLs stay in
    place as a secondary fallback."""
    import cartopy

    downloader = cartopy.config["downloaders"].get(("shapefiles", "gshhs"))
    if downloader is not None:
        downloader.url_template = GSHHG_URL


def add_basemap(ax, mode: str, coast_scale: str, extent) -> None:
    """Draw land/sea (or tiles) under the data."""
    import cartopy.feature as cfeature
    from cartopy.io.img_tiles import GoogleTiles

    ax.set_facecolor(SEA_COLOR)

    if mode == "none":
        return

    if mode in ("osm", "esri-imagery", "esri-ocean"):
        # Tiles are Web Mercator and have to be warped into the map projection,
        # which cartopy does with scipy/pykdtree.
        if all(importlib.util.find_spec(m) is None for m in ("scipy", "pykdtree")):
            print(
                "Tile basemaps need scipy (pip install scipy); "
                "falling back to the GSHHG coastline."
            )
            mode = "gshhs"

    if mode in ("osm", "esri-imagery", "esri-ocean"):
        if mode == "osm":
            tiler = GoogleTiles(style="street")
        elif mode == "esri-imagery":
            tiler = GoogleTiles(
                url="https://server.arcgisonline.com/ArcGIS/rest/services/"
                "World_Imagery/MapServer/tile/{z}/{y}/{x}.jpg"
            )
        else:
            tiler = GoogleTiles(
                url="https://server.arcgisonline.com/ArcGIS/rest/services/"
                "Ocean/World_Ocean_Base/MapServer/tile/{z}/{y}/{x}.jpg"
            )
        try:
            ax.add_image(tiler, 11, interpolation="bilinear")
            return
        except Exception as exc:  # network / tile server problem
            print(f"Could not fetch {mode} tiles ({exc}); falling back to coastlines.")
            mode = "gshhs"

    if mode == "gshhs":
        use_gshhg_mirror()
        land = cfeature.GSHHSFeature(
            scale=coast_scale, levels=[1], facecolor=LAND_COLOR,
            edgecolor=COAST_COLOR, linewidth=0.5, zorder=1,
        )
        lakes = cfeature.GSHHSFeature(
            scale=coast_scale, levels=[2, 3], facecolor=SEA_COLOR,
            edgecolor=COAST_COLOR, linewidth=0.4, zorder=2,
        )
        try:
            # Force the fetch here (features load lazily, and a download that
            # fails at draw time would kill the whole figure). The first run
            # downloads ~150 MB of GSHHG and can take a few minutes; after that
            # it is cached in cartopy's data dir.
            print("Loading GSHHG coastline (first run downloads ~150 MB)...")
            list(land.intersecting_geometries(extent))
            list(lakes.intersecting_geometries(extent))
            # Land first, then lakes/lagoons back in sea colour on top.
            ax.add_feature(land)
            ax.add_feature(lakes)
            return
        except Exception as exc:
            print(
                f"GSHHS coastline unavailable ({exc}); "
                "falling back to Natural Earth (coarser). "
                "Tip: --basemap osm or --basemap esri-imagery uses map tiles instead."
            )
            mode = "natural-earth"

    if mode == "natural-earth":
        ax.add_feature(
            cfeature.NaturalEarthFeature("physical", "land", "10m"),
            facecolor=LAND_COLOR, edgecolor=COAST_COLOR, linewidth=0.5, zorder=1,
        )
        ax.add_feature(
            cfeature.NaturalEarthFeature("physical", "lakes", "10m"),
            facecolor=SEA_COLOR, edgecolor=COAST_COLOR, linewidth=0.4, zorder=2,
        )


def add_gridlines(ax) -> None:
    import cartopy.crs as ccrs

    gl = ax.gridlines(
        crs=ccrs.PlateCarree(), draw_labels=True, linewidth=0.4,
        color="#b9b7ae", alpha=0.7, linestyle=":", zorder=3,
    )
    gl.top_labels = False
    gl.right_labels = False
    gl.xlabel_style = {"size": 7, "color": MUTED}
    gl.ylabel_style = {"size": 7, "color": MUTED}


# ---------------------------------------------------------------------------
# Symbols
# ---------------------------------------------------------------------------


def draw_pie(ax, x, y, values, radius, zorder=10):
    """A pie chart in projected (metre) coordinates, clockwise from 12 o'clock."""
    from matplotlib.patches import Circle, Wedge

    total = float(sum(values))
    if total <= 0:
        return

    start = 90.0
    for value, (_, _, color) in zip(values, CATEGORIES):
        if value <= 0:
            continue
        span = 360.0 * float(value) / total
        if value >= total:  # single-category site: full circle, no seam
            ax.add_patch(
                Circle((x, y), radius, facecolor=color, edgecolor=WEDGE_EDGE_COLOR,
                       linewidth=WEDGE_EDGE_WIDTH, zorder=zorder)
            )
            break
        ax.add_patch(
            Wedge((x, y), radius, start - span, start, facecolor=color,
                  edgecolor=WEDGE_EDGE_COLOR, linewidth=WEDGE_EDGE_WIDTH,
                  zorder=zorder)
        )
        start -= span

    # Outer ring, so small pies stay legible against the sea.
    ax.add_patch(
        Circle((x, y), radius, facecolor="none", edgecolor=PIE_RING_COLOR,
               linewidth=PIE_RING_WIDTH, zorder=zorder + 1)
    )


def metres_to_points(ax, metres: float) -> float:
    """Convert a length in projection metres to typographic points."""
    p0 = ax.transData.transform((0.0, 0.0))
    p1 = ax.transData.transform((metres, 0.0))
    return abs(p1[0] - p0[0]) * 72.0 / ax.figure.dpi


def points_to_metres(ax, points: float) -> float:
    return points / metres_to_points(ax, 1.0)


def separate_symbols(anchors, starts, extents, obstacles, pad, max_shift, bounds,
                     iterations=SEPARATION_ITERATIONS):
    """Push overlapping sites apart.

    Each site is represented by the axis-aligned box covering its symbol AND the
    label hanging under it, given as (ox, oy, hx, hy): the box centre offset from
    the symbol centre, plus half-width and half-height. Every iteration each
    overlapping pair is pushed apart along whichever axis they overlap least,
    each site is pulled gently back towards its true position, and any site
    sitting on map furniture (scale bar, inset, an inside legend) is pushed off
    it. Returns the final centre of every symbol, in data coordinates.
    """
    n = len(anchors)
    pos = [list(p) for p in starts]
    if n == 0:
        return pos

    spring = 0.03      # pull back to the true position
    relax = 0.55       # how much of each overlap to resolve per iteration
    x_lo, y_lo, x_hi, y_hi = bounds

    for _ in range(iterations):
        moved = False

        for i in range(n):
            pos[i][0] += (anchors[i][0] - pos[i][0]) * spring
            pos[i][1] += (anchors[i][1] - pos[i][1]) * spring

        for i in range(n):
            oxi, oyi, hxi, hyi = extents[i]
            for j in range(i + 1, n):
                oxj, oyj, hxj, hyj = extents[j]
                dx = (pos[j][0] + oxj) - (pos[i][0] + oxi)
                dy = (pos[j][1] + oyj) - (pos[i][1] + oyi)
                gap_x = (hxi + hxj + pad) - abs(dx)
                gap_y = (hyi + hyj + pad) - abs(dy)
                if gap_x <= 0.0 or gap_y <= 0.0:
                    continue
                if abs(dx) < 1e-9 and abs(dy) < 1e-9:
                    # Identical coordinates: break the tie deterministically.
                    angle = 2.399963 * i
                    dx, dy = math.cos(angle), math.sin(angle)
                # Resolve along whichever axis overlaps least: the shortest way
                # out, which keeps the map compact.
                if gap_x < gap_y:
                    shift = math.copysign(gap_x * 0.5 * relax, dx if dx else 1.0)
                    pos[i][0] -= shift
                    pos[j][0] += shift
                else:
                    shift = math.copysign(gap_y * 0.5 * relax, dy if dy else 1.0)
                    pos[i][1] -= shift
                    pos[j][1] += shift
                moved = True

        for i in range(n):
            ox, oy, hx, hy = extents[i]
            # Never let a site wander too far from where it was measured...
            dx = pos[i][0] - anchors[i][0]
            dy = pos[i][1] - anchors[i][1]
            dist = math.hypot(dx, dy)
            if dist > max_shift:
                pos[i][0] = anchors[i][0] + dx / dist * max_shift
                pos[i][1] = anchors[i][1] + dy / dist * max_shift
            # ...nor off the edge of the map, label included.
            pos[i][0] = min(max(pos[i][0], x_lo + hx - ox), x_hi - hx - ox)
            pos[i][1] = min(max(pos[i][1], y_lo + hy - oy), y_hi - hy - oy)

        # Clearing the furniture is a hard constraint, so it goes last and is
        # allowed to overrule the displacement cap -- a symbol hidden under the
        # legend is worse than one that had to travel to get out from under it.
        # Repeat until settled: escaping one box can land a symbol on another.
        for i in range(n):
            for _attempt in range(6):
                hit_any = False
                for box in obstacles:
                    pos[i][0], pos[i][1], hit = push_out_of_box(
                        pos[i][0], pos[i][1], extents[i], box, bounds, obstacles
                    )
                    hit_any = hit_any or hit
                moved = moved or hit_any
                if not hit_any:
                    break

        if not moved:
            break

    return pos


def merge_boxes(boxes, tol=0.0):
    """Union overlapping or nearly touching keep-out boxes, so a symbol cannot
    be bounced from one straight into its neighbour (the legend and the size key
    sit directly on top of each other)."""
    boxes = [list(b) for b in boxes]
    merged = True
    while merged:
        merged = False
        for i in range(len(boxes)):
            for j in range(i + 1, len(boxes)):
                a, b = boxes[i], boxes[j]
                if (a[0] - tol <= b[2] and b[0] - tol <= a[2]
                        and a[1] - tol <= b[3] and b[1] - tol <= a[3]):
                    boxes[i] = [min(a[0], b[0]), min(a[1], b[1]),
                                max(a[2], b[2]), max(a[3], b[3])]
                    boxes.pop(j)
                    merged = True
                    break
            if merged:
                break
    return [tuple(b) for b in boxes]


def push_out_of_box(x, y, extent, box, bounds=None, others=()):
    """Move the site centred at (x, y) so that its symbol+label box `extent`
    (ox, oy, hx, hy) clears the furniture box `box` (x0, y0, x1, y1). Returns
    (x, y, moved).

    Two escape routes are ruled out before the nearest one is taken: those that
    land off the map (the site would just be clamped straight back in) and those
    that land inside another furniture box (the legend and the size key sit on
    top of each other, and a site would ping-pong between them).
    """
    ox, oy, hx, hy = extent
    x0, y0, x1, y1 = box
    bx, by = x + ox, y + oy
    if bx + hx <= x0 or bx - hx >= x1 or by + hy <= y0 or by - hy >= y1:
        return x, y, False

    escapes = [
        (abs(bx + hx - x0), (x0 - hx - ox, y)),   # push west
        (abs(x1 + hx - bx), (x1 + hx - ox, y)),   # push east
        (abs(by + hy - y0), (x, y0 - hy - oy)),   # push south
        (abs(y1 + hy - by), (x, y1 + hy - oy)),   # push north
    ]

    def on_map(point):
        if bounds is None:
            return True
        bx0, by0, bx1, by1 = bounds
        return (bx0 + hx <= point[0] + ox <= bx1 - hx
                and by0 + hy <= point[1] + oy <= by1 - hy)

    def clear_of_others(point):
        cx, cy = point[0] + ox, point[1] + oy
        for other in others:
            if other == box:
                continue
            if (cx + hx > other[0] and cx - hx < other[2]
                    and cy + hy > other[1] and cy - hy < other[3]):
                return False
        return True

    escapes = (
        [e for e in escapes if on_map(e[1]) and clear_of_others(e[1])]
        or [e for e in escapes if on_map(e[1])]
        or escapes
    )

    _, (nx, ny) = min(escapes, key=lambda e: e[0])
    return nx, ny, True


LABEL_GAP_PT = 4.0     # gap between a symbol and the label under it


def measure_labels(fig, ax, texts):
    """Width and height of each site label, in points. Measured once -- the
    label's size does not change as the symbol is moved around."""
    fig.canvas.draw()
    renderer = fig.canvas.get_renderer()
    to_points = 72.0 / fig.dpi
    sizes = []
    for text in texts:
        artist = ax.text(0.0, 0.0, text, fontsize=SITE_LABEL_SIZE)
        bbox = artist.get_window_extent(renderer=renderer)
        sizes.append((bbox.width * to_points, bbox.height * to_points))
        artist.remove()
    return sizes


def site_extents(ax, radii, label_sizes, label_offsets):
    """Box covering each site's symbol and its label, as (ox, oy, hx, hy) in
    data units relative to the symbol centre."""
    extents = []
    gap = points_to_metres(ax, LABEL_GAP_PT)
    for radius, size, offset in zip(radii, label_sizes, label_offsets):
        if size is None:
            extents.append((0.0, 0.0, radius, radius))
            continue
        half_w = points_to_metres(ax, size[0] * 0.5)
        height = points_to_metres(ax, size[1])
        dx = points_to_metres(ax, offset[0])
        dy = points_to_metres(ax, offset[1])
        # Symbol spans [-r, +r]; the label hangs below it, centred on dx.
        x_lo = min(-radius, dx - half_w)
        x_hi = max(radius, dx + half_w)
        y_lo = min(-radius, dy - radius - gap - height)
        y_hi = radius
        extents.append((
            (x_lo + x_hi) * 0.5, (y_lo + y_hi) * 0.5,
            (x_hi - x_lo) * 0.5, (y_hi - y_lo) * 0.5,
        ))
    return extents


def artist_box_in_data(ax, artist):
    """Bounding box of a drawn artist, in data (metre) coordinates."""
    inv = ax.transData.inverted()
    bbox = artist.get_window_extent()
    x0, y0 = inv.transform((bbox.x0, bbox.y0))
    x1, y1 = inv.transform((bbox.x1, bbox.y1))
    return (min(x0, x1), min(y0, y1), max(x0, x1), max(y0, y1))


def nice_size_steps(max_total: int) -> list[int]:
    """Three round-ish counts for the pie-size key."""
    if max_total <= 3:
        return sorted({1, max(1, max_total)})
    candidates = [1, 2, 5, 10, 20, 25, 50, 100, 200, 250, 500, 1000]
    steps = [c for c in candidates if c < max_total]
    if len(steps) >= 2:
        steps = [steps[0], steps[len(steps) // 2], max_total]
    else:
        steps = steps + [max_total]
    return sorted(set(steps))


# ---------------------------------------------------------------------------
# Map furniture
# ---------------------------------------------------------------------------


def add_scalebar(ax, x_frac=0.06, y_frac=0.06):
    """Two-tone metric scale bar; data units are metres (UTM). Returns its
    footprint (x0, y0, x1, y1) in data coordinates."""
    from matplotlib.patches import Rectangle

    x0, x1 = ax.get_xlim()
    y0, y1 = ax.get_ylim()
    width_m = x1 - x0

    target = width_m / 4.0
    choices = [1e3, 2e3, 5e3, 1e4, 2e4, 2.5e4, 5e4, 1e5, 2e5]
    length = min(choices, key=lambda c: abs(c - target))

    bar_x = x0 + x_frac * width_m
    bar_y = y0 + y_frac * (y1 - y0)
    bar_h = 0.008 * (y1 - y0)

    half = length / 2.0
    for start, color in [(bar_x, "#0b0b0b"), (bar_x + half, "#ffffff")]:
        ax.add_patch(
            Rectangle((start, bar_y), half, bar_h, facecolor=color,
                      edgecolor="#0b0b0b", linewidth=0.6, zorder=20)
        )
    for value, xpos in [(0, bar_x), (length / 2, bar_x + half), (length, bar_x + length)]:
        ax.text(
            xpos, bar_y + bar_h * 1.6, f"{value / 1000:g}", ha="center", va="bottom",
            fontsize=6.5, color=INK, zorder=21,
        )
    ax.text(
        bar_x + length * 1.06, bar_y + bar_h * 0.5, "km", ha="left", va="center",
        fontsize=6.5, color=INK, zorder=21,
    )
    return (
        bar_x - points_to_metres(ax, 4.0),
        bar_y - points_to_metres(ax, 3.0),
        bar_x + length + points_to_metres(ax, 18.0),
        bar_y + bar_h + points_to_metres(ax, 10.0),
    )


def add_north_arrow(ax, x_frac=0.955, y_frac=0.90) -> None:
    """Grid north. The Amvrakikos Gulf sits on the central meridian of UTM zone
    34 (21 E), so grid north and true north are the same to within ~0.1 deg."""
    ax.annotate(
        "N",
        xy=(x_frac, y_frac), xycoords="axes fraction",
        xytext=(x_frac, y_frac - 0.085), textcoords="axes fraction",
        ha="center", va="center", fontsize=10, fontweight="bold", color=INK,
        arrowprops=dict(arrowstyle="-|>", facecolor=INK, edgecolor=INK, linewidth=1.4),
        zorder=25,
    )


GREECE_EXTENT = [19.0, 29.0, 34.5, 41.9]


def add_inset_axes(fig, rect, extent):
    """Draw the locator map of Greece in `rect` (figure fractions), with a red
    box around the study area. Returns the inset axes."""
    import cartopy.crs as ccrs
    import cartopy.feature as cfeature
    from matplotlib.patches import Rectangle

    inset = fig.add_axes(rect, projection=ccrs.PlateCarree())
    inset.set_extent(GREECE_EXTENT, crs=ccrs.PlateCarree())
    inset.set_facecolor(SEA_COLOR)
    inset.add_feature(
        cfeature.NaturalEarthFeature("physical", "land", "50m"),
        facecolor=LAND_COLOR, edgecolor=COAST_COLOR, linewidth=0.3,
    )
    inset.add_patch(
        Rectangle(
            (extent[0], extent[2]), extent[1] - extent[0], extent[3] - extent[2],
            transform=ccrs.PlateCarree(), facecolor="none", edgecolor="#d03b3b",
            linewidth=1.2, zorder=10,
        )
    )
    for spine in inset.spines.values():
        spine.set_edgecolor(MUTED)
        spine.set_linewidth(0.6)

    return inset


def inset_aspect() -> float:
    """Height/width of the locator map as drawn (equal-aspect PlateCarree)."""
    return ((GREECE_EXTENT[3] - GREECE_EXTENT[2])
            / (GREECE_EXTENT[1] - GREECE_EXTENT[0]))


def add_inset(fig, ax, extent, right_frac=None, width_in=INSET_WIDTH_IN):
    """Locator map in the map's south-east corner, its right border aligned with
    `right_frac` (a figure fraction -- normally the legend's right edge). Returns
    its footprint (x0, y0, x1, y1) in data coordinates, so sites can be kept off
    it."""
    fig_w, fig_h = fig.get_figwidth(), fig.get_figheight()
    pos = ax.get_position()
    if right_frac is None:
        right_frac = pos.x1 - 0.12 / fig_w
    inset = add_inset_axes(
        fig,
        [right_frac - width_in / fig_w, pos.y0 + 0.12 / fig_h,
         width_in / fig_w, width_in * inset_aspect() / fig_h],
        extent,
    )
    return artist_box_in_data(ax, inset)


def add_legend(ax):
    """Category legend drawn in the map's upper-right corner. Returns the Legend
    so the size key can be right-aligned underneath it."""
    legend = ax.legend(
        handles=legend_handles(), loc="upper right", frameon=True, framealpha=0.94,
        facecolor="white", edgecolor="#c3c2b7", fontsize=8,
        labelspacing=0.7, borderpad=0.7, handletextpad=0.9,
    )
    legend.set_zorder(30)
    # Square the frame with zero outer padding, so the border the reader sees is
    # exactly the box we measure -- that is what lets the size key and the inset
    # line up with it.
    legend.get_frame().set_boxstyle("square", pad=0.0)
    for text in legend.get_texts():
        text.set_color(INK)
    return legend


def legend_handles():
    """The category swatches plus the "no Pinna" marker, shared by both legend
    layouts."""
    from matplotlib.lines import Line2D
    from matplotlib.patches import Patch

    handles = [Patch(facecolor=color, edgecolor=WEDGE_EDGE_COLOR, label=label)
               for _, label, color in CATEGORIES]
    handles.append(
        Line2D([], [], linestyle="none", marker="x", color=NO_PINNA_COLOR,
               markersize=NO_PINNA_MARKER_SIZE, markeredgewidth=1.6,
               label="Surveyed,\nno Pinna found")
    )
    return handles


def add_legend_panel(fig, ax, left_frac, top_frac):
    """Category legend in the figure margin, outside the map frame. Returns
    (legend, height in figure fractions)."""
    legend = fig.legend(
        handles=legend_handles(), loc="upper left",
        bbox_to_anchor=(left_frac, top_frac),
        frameon=True, framealpha=1.0, facecolor="white", edgecolor="#c3c2b7",
        fontsize=8, labelspacing=0.7, borderpad=0.7, handletextpad=0.9,
    )
    legend.get_frame().set_boxstyle("square", pad=0.0)
    for text in legend.get_texts():
        text.set_color(INK)

    fig.canvas.draw()
    height_frac = legend.get_window_extent().height / fig.bbox.height
    return legend, height_frac


def add_size_key_panel(fig, ax, left_frac, top_frac, radius_of, steps) -> None:
    """Proportional-symbol key in the figure margin. The panel is dimensioned so
    that one data unit is one point, which makes the circles exactly the size of
    the pies on the map."""
    from matplotlib.patches import Circle

    pad, leader, text_gap, title_h = 7.0, 9.0, 3.0, 13.0
    r_big = metres_to_points(ax, radius_of(max(steps)))
    digits = max(len(str(n)) for n in steps)
    width_pt = 2.0 * pad + 2.0 * r_big + leader + text_gap + 6.5 * digits
    height_pt = 2.0 * pad + 2.0 * r_big + title_h

    panel_w = width_pt / 72.0 / fig.get_figwidth()
    panel_h = height_pt / 72.0 / fig.get_figheight()
    key_ax = fig.add_axes([left_frac, top_frac - panel_h, panel_w, panel_h])
    key_ax.set_xlim(0.0, width_pt)
    key_ax.set_ylim(0.0, height_pt)
    key_ax.set_xticks([])
    key_ax.set_yticks([])
    key_ax.patch.set_facecolor("white")
    for spine in key_ax.spines.values():
        spine.set_edgecolor("#c3c2b7")
        spine.set_linewidth(0.8)

    key_ax.text(pad, height_pt - 2.0, "Pinna per site", ha="left", va="top",
                fontsize=8, color=INK)

    baseline = pad
    centre_x = pad + r_big
    for n in sorted(steps, reverse=True):
        r = metres_to_points(ax, radius_of(n))
        key_ax.add_patch(
            Circle((centre_x, baseline + r), r, facecolor="none",
                   edgecolor=PIE_RING_COLOR, linewidth=0.8)
        )
        key_ax.plot([centre_x, pad + 2.0 * r_big + leader], [baseline + 2.0 * r] * 2,
                    color=PIE_RING_COLOR, linewidth=0.5)
        key_ax.text(pad + 2.0 * r_big + leader + text_gap, baseline + 2.0 * r,
                    f"{n}", ha="left", va="center", fontsize=7.5, color=INK)


def add_size_key(ax, legend, radius_of, steps):
    """Proportional-symbol key: nested circles at exactly the size used on the
    map, drawn in data (metre) units directly under the category legend and
    sharing its right-hand border. Returns its footprint (x0, y0, x1, y1) in data
    coordinates."""
    from matplotlib.patches import Circle, Rectangle

    fig = ax.figure
    fig.canvas.draw()  # so the legend has a real extent
    inv = ax.transData.inverted()
    bbox = legend.get_window_extent()
    right, legend_bottom = inv.transform((bbox.x1, bbox.y0))

    pad = points_to_metres(ax, 7.0)
    gap = points_to_metres(ax, 6.0)
    leader = points_to_metres(ax, 9.0)
    line_h = points_to_metres(ax, 10.0)
    text_w = points_to_metres(ax, 8.0 + 6.0 * max(len(str(n)) for n in steps))

    r_big = radius_of(max(steps))
    box_w = 2.0 * pad + 2.0 * r_big + leader + text_w
    box_h = 2.0 * pad + 2.0 * r_big + line_h * 1.6
    box_top = legend_bottom - gap
    box_bottom = box_top - box_h
    left = right - box_w   # right borders of the two boxes line up

    ax.add_patch(
        Rectangle((left, box_bottom), box_w, box_h, facecolor="white", alpha=0.94,
                  edgecolor="#c3c2b7", linewidth=0.8, zorder=29)
    )
    ax.text(
        left + pad, box_top - pad, "Pinna per site", ha="left", va="top",
        fontsize=8, color=INK, zorder=31,
    )

    baseline = box_bottom + pad
    centre_x = left + pad + r_big
    for n in sorted(steps, reverse=True):
        r = radius_of(n)
        ax.add_patch(
            Circle((centre_x, baseline + r), r, facecolor="none",
                   edgecolor=PIE_RING_COLOR, linewidth=0.8, zorder=30)
        )
        ax.plot(
            [centre_x, left + pad + 2.0 * r_big + leader], [baseline + 2.0 * r] * 2,
            color=PIE_RING_COLOR, linewidth=0.5, zorder=30,
        )
        ax.text(
            left + pad + 2.0 * r_big + leader + points_to_metres(ax, 2.0),
            baseline + 2.0 * r, f"{n}", ha="left", va="center", fontsize=7.5,
            color=INK, zorder=31,
        )

    return (left, box_bottom, left + box_w, box_top)


# ---------------------------------------------------------------------------
# Main
# ---------------------------------------------------------------------------


def build_map(df, args) -> None:
    import cartopy.crs as ccrs
    import matplotlib
    matplotlib.use("Agg")
    import matplotlib.pyplot as plt
    from matplotlib import patheffects

    max_total = int(df["Total"].max())
    size_steps = nice_size_steps(max_total)
    metrics = furniture_metrics(args, size_steps)

    # The legend, size key and locator inset are stacked inside the map against
    # its eastern edge; the extent is widened east so that strip is empty map.
    # --legend-outside moves all three into a panel beside the map instead.
    axes_w_pt = args.width * AXES_RECT[2] * 72.0
    furniture_pt = max(metrics["legend_w"], metrics["key_w"],
                       INSET_WIDTH_IN * 72.0 if args.inset else 0.0)
    panel_in = 0.0
    east_room = 0.0
    if args.legend_outside:
        panel_in = max(metrics["panel_w"] / 72.0, INSET_WIDTH_IN)
    else:
        east_room = (
            args.right_band if args.right_band >= 0.0
            else RIGHT_BAND_FRAC if RIGHT_BAND_FRAC is not None
            else min((furniture_pt + 26.0) / axes_w_pt, 0.40)
        )

    extent = args.extent or MAP_EXTENT or data_extent(
        df, EXTENT_PAD_FRAC, 0.0, east_room
    )

    zone = utm_zone(float(df["Lon"].mean()))
    proj = ccrs.UTM(zone, southern_hemisphere=bool(df["Lat"].mean() < 0))
    geo = ccrs.PlateCarree()

    # The panel is extra paper: the map itself keeps the requested width.
    gap_in = 0.12
    margin_in = (panel_in + gap_in + 0.08) if panel_in else 0.0
    fig_width = args.width + margin_in
    axes_rect = (AXES_RECT[0] * args.width / fig_width, AXES_RECT[1],
                 AXES_RECT[2] * args.width / fig_width, AXES_RECT[3])
    panel_left = (AXES_RECT[0] + AXES_RECT[2]) * args.width / fig_width \
        + gap_in / fig_width

    height = args.height
    if height is None:
        # Keep the paper roughly the shape of the map, so an east-west gulf does
        # not end up with big empty bands above and below it -- but never so
        # short that the panel contents run off the bottom.
        stack_in = metrics["stack_h"] / 72.0
        if args.inset:
            # Legend + key at the top, inset at the bottom of the same strip.
            inset_w = panel_in if args.legend_outside else INSET_WIDTH_IN
            stack_in += inset_w * inset_aspect() + 0.25
        if not args.legend_outside:
            stack_in += 0.5   # the north arrow shares the strip
        dx, dy = projected_span(proj, geo, extent)
        axes_h_in = max(fig_width * axes_rect[2] * (dy / dx), stack_in)
        height = min(max(axes_h_in / axes_rect[3], 3.5), 14.0)

    fig = plt.figure(figsize=(fig_width, height), dpi=args.dpi)
    ax = fig.add_axes(list(axes_rect), projection=proj)
    ax.set_extent(extent, crs=geo)

    add_basemap(ax, args.basemap, args.coast_scale, extent)
    add_gridlines(ax)

    # --- pie radius scale: area proportional to count -----------------------
    x0, x1 = ax.get_xlim()
    map_width_m = x1 - x0

    projected = [proj.transform_point(lon, lat, geo)
                 for lon, lat in zip(df["Lon"], df["Lat"])]
    # Size the pies against the span the sites actually occupy, not the widened
    # map -- otherwise reserving side bands would inflate every pie and undo the
    # spacing it just bought.
    site_span = max(p[0] for p in projected) - min(p[0] for p in projected)
    pie_basis = max(site_span * 1.1, 0.25 * map_width_m)
    r_max = PIE_MAX_FRAC * pie_basis * args.pie_scale
    r_min = PIE_MIN_FRAC * pie_basis * args.pie_scale

    def radius_of(n: float) -> float:
        if max_total <= 0 or n <= 0:
            return 0.0
        return max(r_min, r_max * math.sqrt(float(n) / max_total))

    # --- furniture first: inside the map it doubles as a keep-out zone -------
    obstacles = [add_scalebar(ax)]
    if args.legend_outside:
        panel_top = axes_rect[1] + axes_rect[3]
        legend, legend_h = add_legend_panel(fig, ax, panel_left, panel_top)
        add_size_key_panel(
            fig, ax, panel_left, panel_top - legend_h - 0.012, radius_of, size_steps
        )
        if args.inset:
            # Foot of the panel, aligned with the map frame.
            add_inset_axes(
                fig,
                [panel_left, axes_rect[1], panel_in / fig_width,
                 panel_in * inset_aspect() / height],
                extent,
            )
        add_north_arrow(ax)
    else:
        # Legend, size key, north arrow and inset stack down the empty eastern
        # strip of the map, all sharing one right-hand border.
        legend = add_legend(ax)
        # add_size_key() renders the figure, which is what gives the legend a
        # real window extent -- so measure the legend only after that call.
        key_box = add_size_key(ax, legend, radius_of, size_steps)
        legend_box = artist_box_in_data(ax, legend)
        obstacles.extend([key_box, legend_box])
        if args.inset:
            right_frac = legend.get_window_extent().x1 / fig.bbox.width
            obstacles.append(add_inset(fig, ax, extent, right_frac=right_frac))
        y0d, y1d = ax.get_ylim()
        add_north_arrow(
            ax,
            x_frac=((legend_box[0] + legend_box[2]) * 0.5 - x0) / (x1 - x0),
            y_frac=(key_box[1] - y0d) / (y1d - y0d) - 0.035,
        )
    if args.title:
        fig.suptitle(args.title, fontsize=13, color=INK, y=0.985,
                     x=axes_rect[0] + axes_rect[2] / 2.0)

    # --- where each symbol goes ---------------------------------------------
    anchors, starts, radii = [], [], []
    for (_, row), (px, py) in zip(df.iterrows(), projected):
        anchors.append((px, py))
        dx_km, dy_km = SITE_OFFSETS.get(row["SITE"], (0.0, 0.0))
        starts.append((px + dx_km * 1000.0, py + dy_km * 1000.0))
        total = float(row["Total"])
        radii.append(
            radius_of(total) if total > 0
            else points_to_metres(ax, NO_PINNA_MARKER_SIZE * 0.5 + 1.0)
        )

    # Each site claims a box covering its symbol and the label under it, so the
    # names are kept apart just like the pies.
    labels = [
        row["SITE"] if not args.counts else f"{row['SITE']} (n={int(row['Total'])})"
        for _, row in df.iterrows()
    ]
    label_offsets = [LABEL_OFFSETS.get(site, (0.0, 0.0)) for site in df["SITE"]]
    label_sizes = (measure_labels(fig, ax, labels) if args.labels
                   else [None] * len(df))
    extents = site_extents(ax, radii, label_sizes, label_offsets)

    if args.separate:
        y0, y1 = ax.get_ylim()
        # Only genuinely overlapping boxes are merged; boxes that merely sit
        # near each other stay separate, so the keep-out area does not grow
        # beyond the furniture actually drawn.
        obstacles = merge_boxes(obstacles)
        positions = separate_symbols(
            anchors, starts, extents, obstacles,
            pad=points_to_metres(ax, args.separation_pad),
            max_shift=SEPARATION_MAX_SHIFT_FRAC * map_width_m * args.separation_reach,
            bounds=(x0, y0, x1, y1),
        )
    else:
        positions = [list(p) for p in starts]

    # --- symbols ------------------------------------------------------------
    halo = [patheffects.withStroke(linewidth=2.0, foreground="white")]
    displaced = 0
    for (_, row), (true_x, true_y), (cx, cy), radius, label, (dx_pt, dy_pt) in zip(
        df.iterrows(), anchors, positions, radii, labels, label_offsets
    ):
        # Leader line back to the true position, stopping at the symbol edge.
        shift = math.hypot(cx - true_x, cy - true_y)
        if shift > max(radius * 0.25, points_to_metres(ax, 3.0)):
            displaced += 1
            ux, uy = (true_x - cx) / shift, (true_y - cy) / shift
            ax.plot(
                [cx + ux * radius, true_x], [cy + uy * radius, true_y],
                color=LEADER_COLOR, linewidth=LEADER_WIDTH, solid_capstyle="round",
                zorder=8,
            )
            ax.plot([true_x], [true_y], marker="o", markersize=2.2,
                    color=LEADER_COLOR, linestyle="none", zorder=9)

        total = float(row["Total"])
        if total > 0:
            values = [float(row[key]) for key, _, _ in CATEGORIES]
            draw_pie(ax, cx, cy, values, radius)
        else:
            ax.plot(
                [cx], [cy], marker="x", markersize=NO_PINNA_MARKER_SIZE,
                markeredgewidth=1.6, color=NO_PINNA_COLOR, linestyle="none",
                zorder=12,
            )

        if args.labels:
            # Same geometry the separation pass reserved space for.
            offset = -(metres_to_points(ax, radius) + LABEL_GAP_PT) + dy_pt
            ax.annotate(
                label, xy=(cx, cy), xytext=(dx_pt, offset), textcoords="offset points",
                ha="center", va="top", fontsize=SITE_LABEL_SIZE,
                color=SITE_LABEL_COLOR, zorder=15, path_effects=halo,
            )

    for spine in ax.spines.values():
        spine.set_edgecolor(MUTED)
        spine.set_linewidth(0.8)

    out = Path(args.output)
    fig.savefig(out, dpi=args.dpi, facecolor="white")
    print(f"Wrote {out.resolve()}")
    if args.pdf:
        pdf = out.with_suffix(".pdf")
        fig.savefig(pdf, facecolor="white")
        print(f"Wrote {pdf.resolve()}")
    plt.close(fig)

    n_pies = int((df["Total"] > 0).sum())
    print(
        f"{len(df)} site(s): {n_pies} with Pinna (pies), "
        f"{len(df) - n_pies} surveyed without Pinna (x). "
        f"Largest site n = {max_total}. "
        f"{displaced} symbol(s) displaced and connected by a leader line."
    )


def parse_args(argv=None):
    p = argparse.ArgumentParser(
        description="Pinna nobilis pie-chart map of the Amvrakikos Gulf.",
        formatter_class=argparse.ArgumentDefaultsHelpFormatter,
    )
    p.add_argument("-i", "--input", default=DEFAULT_INPUT,
                   help="CSV/XLSX exported from the site_summary tibble")
    p.add_argument("-o", "--output", default=DEFAULT_OUTPUT, help="output PNG")
    p.add_argument("--pdf", action="store_true", help="also write a vector PDF")
    p.add_argument("--demo", action="store_true",
                   help="use synthetic data to preview the layout")
    p.add_argument("--basemap", default="gshhs",
                   choices=["gshhs", "natural-earth", "osm", "esri-imagery",
                            "esri-ocean", "none"],
                   help="background: GSHHG coastline, Natural Earth, or map tiles")
    p.add_argument("--coast-scale", default="h", choices=["c", "l", "i", "h", "f"],
                   help="GSHHG coastline resolution (h = high, f = full)")
    p.add_argument("--extent", type=float, nargs=4, default=None,
                   metavar=("LON_MIN", "LON_MAX", "LAT_MIN", "LAT_MAX"),
                   help="map extent; default fits the sites")
    p.add_argument("--pie-scale", type=float, default=1.0,
                   help="multiply all pie radii (tune if pies overlap)")
    p.add_argument("--no-separate", dest="separate", action="store_false",
                   help="draw symbols exactly on their coordinates, overlaps and all")
    p.add_argument("--separation-pad", type=float, default=SEPARATION_PAD_PT,
                   help="clear space to keep between two symbols, in points")
    p.add_argument("--separation-reach", type=float, default=1.0,
                   help="multiply how far a symbol may be pushed from its site")
    p.add_argument("--right-band", type=float, default=-1.0,
                   help="fraction of the map width kept clear on the east side "
                        "for the legend, size key and inset "
                        "(-1 = size it from the legend)")
    p.add_argument("--legend-outside", action="store_true",
                   help="move the legend, size key and inset into a panel beside "
                        "the map instead of drawing them on it")
    p.add_argument("--no-labels", dest="labels", action="store_false",
                   help="do not print site names")
    p.add_argument("--counts", action="store_true",
                   help="append (n=...) to each site label")
    p.add_argument("--no-inset", dest="inset", action="store_false",
                   help="omit the locator map of Greece")
    p.add_argument("--title", default=TITLE if SHOW_TITLE else "",
                   help='figure title ("" for none)')
    p.add_argument("--width", type=float, default=FIG_WIDTH_IN,
                   help="figure width in inches")
    p.add_argument("--height", type=float, default=FIG_HEIGHT_IN,
                   help="figure height in inches (default: fit to the map aspect)")
    p.add_argument("--dpi", type=int, default=DPI)
    p.add_argument("-y", "--yes", action="store_true",
                   help="install missing packages without asking")
    p.set_defaults(labels=True, inset=SHOW_INSET, separate=AUTO_SEPARATE,
                   legend_outside=False)
    return p.parse_args(argv)


def main(argv=None) -> None:
    args = parse_args(argv)
    ensure_packages(assume_yes=args.yes)
    df = demo_data() if args.demo else load_data(Path(args.input))
    if args.demo:
        print("DEMO MODE -- synthetic counts and coordinates, not real survey data.")
    build_map(df, args)


if __name__ == "__main__":
    main()
