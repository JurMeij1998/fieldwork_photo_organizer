#!/usr/bin/env python3
"""
organize_photoquadrats.py  --  CaRe field photo organiser (v2)
================================================================

Automates end-of-day organisation of photoquadrat images according to the
CaRe Field Guidelines.

INPUT (v2)
----------
Point the script at a day's SOURCE folder for one dive SITE. That folder must
contain one subfolder per depth range, named by depth:

    <source>/
        15m/   <- photos taken at 15 m
        5m/    <- photos taken at 5 m
        1m/    <- photos taken at 0-1 m
                  (any of these may be absent, e.g. no shallow range on a
                   boat dive; folder names are matched case-insensitively and
                   also accept "15", "5", "1", "0" etc.)

There is NO limit on the number of photos per depth -- every image in each
depth subfolder is organised.

WHAT IT DOES
------------
1. Detects the depth subfolders and maps them to the guideline depth codes:
       15m -> 15,   5m -> 5,   1m -> 0
2. Within each depth, orders the photos by EXIF "DateTimeOriginal" (the real
   shutter time). If any photo in a depth lacks EXIF time, it falls back to
   sorting that depth by filename and prints a note.
3. Renames each photo   LOCATION_SITE_DEPTH_PHOTO   (e.g. LESV_2_15_3.jpg),
   numbering 1..N in order within each depth.
4. Builds / reuses the folder structure and copies the renamed files in:
       <DEST>/LESVOS/LESV_2_26-05-2026/15/LESV_2_15_1.jpg ...
                                       /5/ ...
                                       /0/ ...

NOTES
-----
* Files are COPIED, not moved -- the source stays intact as your raw backup
  (as the guidelines recommend). Set MOVE_INSTEAD = True to move instead.
* Nothing is written until you review a preview and type 'y' to confirm.
* Pillow is installed automatically on first run if it's missing.

REQUIREMENTS
------------
Python 3. Pillow is auto-installed if absent. For iPhone/HEIC photos the
script also uses pillow-heif if available (pip install pillow-heif).

USAGE
-----
    python organize_photoquadrats.py
and answer the prompts. (Advanced: pass values as flags, see --help.)
"""

import argparse
import os
import shutil
import subprocess
import sys
from datetime import datetime


def _pip_install(package):
    """Try a normal pip install; retry with --break-system-packages if needed."""
    base = [sys.executable, "-m", "pip", "install", package]
    try:
        subprocess.check_call(base)
        return True
    except subprocess.CalledProcessError:
        # Some Linux Pythons are "externally managed"; this flag allows install.
        try:
            subprocess.check_call(base + ["--break-system-packages"])
            return True
        except Exception:
            return False


def _ensure(package, import_name=None, required=True):
    """Import a package, pip-installing it automatically if it's missing."""
    import_name = import_name or package
    try:
        return __import__(import_name)
    except ImportError:
        print(f"'{package}' is not installed -- installing it now "
              "(this only happens once)...")
        if _pip_install(package):
            return __import__(import_name)
        msg = (f"Could not auto-install '{package}'.\n"
               f"Please install it manually:  pip install {package}")
        if required:
            sys.exit(msg)
        print(msg)
        return None


_ensure("pillow", "PIL")
from PIL import Image

# Optional HEIC support (iPhone). Ignored silently if not installed.
try:
    import pillow_heif  # type: ignore
    pillow_heif.register_heif_opener()
except Exception:
    pass

# ---------------------------------------------------------------------------
# Settings you may want to tweak
# ---------------------------------------------------------------------------
MOVE_INSTEAD = False          # False = copy (safe, keeps originals); True = move
DEPTH_ORDER = ["15", "5", "0"]   # deepest-first, used for output ordering
IMAGE_EXTS = {".jpg", ".jpeg", ".png", ".tif", ".tiff", ".heic", ".heif"}
EXIF_DATETIME_ORIGINAL = 36867   # EXIF tag id for DateTimeOriginal

# Incoming subfolder name (normalised) -> guideline depth code
DEPTH_CODE = {"15": "15", "5": "5", "1": "0", "0": "0"}


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------
def normalize_depth_name(name):
    """'15m' -> '15', ' 5 m ' -> '5', '1m' -> '1'."""
    s = name.strip().lower().replace(" ", "")
    if s.endswith("m"):
        s = s[:-1]
    return s


def get_shutter_time(path):
    """Return a datetime from EXIF DateTimeOriginal, or None if unavailable."""
    try:
        with Image.open(path) as im:
            exif = im.getexif()
            raw = exif.get(EXIF_DATETIME_ORIGINAL) or exif.get(306)
            if not raw:
                return None
            return datetime.strptime(str(raw).strip(), "%Y:%m:%d %H:%M:%S")
    except Exception:
        return None


def gather_images(folder):
    """Return list of (path, shutter_time) for image files directly in folder."""
    out = []
    for name in os.listdir(folder):
        full = os.path.join(folder, name)
        if os.path.isfile(full) and os.path.splitext(name)[1].lower() in IMAGE_EXTS:
            out.append((full, get_shutter_time(full)))
    return out


def order_images(images):
    """Sort by EXIF time if all have it; otherwise fall back to filename order.

    Returns (ordered_list, used_time_ordering: bool).
    """
    if images and all(t is not None for _, t in images):
        return sorted(images, key=lambda pt: pt[1]), True
    return sorted(images, key=lambda pt: os.path.basename(pt[0]).lower()), False


def find_depth_folders(source):
    """Return ({depth_code: [image_folders]}, [unknown_subfolder_names])."""
    matched, unknown = {}, []
    for name in sorted(os.listdir(source)):
        full = os.path.join(source, name)
        if not os.path.isdir(full):
            continue
        key = normalize_depth_name(name)
        if key in DEPTH_CODE:
            matched.setdefault(DEPTH_CODE[key], []).append(full)
        else:
            unknown.append(name)
    return matched, unknown


# ---------------------------------------------------------------------------
# Core planning logic
# ---------------------------------------------------------------------------
def build_plan(source, code, site, dest_root, loc_folder, date_str):
    """Return (plan, summary, unknown). Raises ValueError on unusable input.

    plan    : list of (src_path, dest_path)
    summary : list of (depth_code, count, used_time_ordering)
    unknown : list of ignored subfolder names
    """
    matched, unknown = find_depth_folders(source)
    if not matched:
        raise ValueError(
            "No depth subfolders found. Expected subfolders named like "
            "'15m', '5m', '1m' inside:\n  " + source
            + (("\n  (found instead: " + ", ".join(unknown) + ")")
               if unknown else ""))

    site_folder = f"{code}_{site}_{date_str}"
    plan, summary = [], []
    for depth in DEPTH_ORDER:
        if depth not in matched:
            continue
        # Combine images from all folders that mapped to this depth code.
        images = []
        for folder in matched[depth]:
            images.extend(gather_images(folder))
        if not images:
            summary.append((depth, 0, True))
            continue
        ordered, used_time = order_images(images)
        for i, (src, _) in enumerate(ordered, start=1):
            ext = os.path.splitext(src)[1].lower()
            ext = ".jpg" if ext == ".jpeg" else ext
            new_name = f"{code}_{site}_{depth}_{i}{ext}"
            dest_dir = os.path.join(dest_root, loc_folder, site_folder, depth)
            plan.append((src, os.path.join(dest_dir, new_name)))
        summary.append((depth, len(ordered), used_time))
    if not plan:
        raise ValueError("Depth subfolders were found but contained no images.")
    return plan, summary, unknown


# ---------------------------------------------------------------------------
# Interactive
# ---------------------------------------------------------------------------
def prompt(text, default=None):
    suffix = f" [{default}]" if default else ""
    val = input(f"{text}{suffix}: ").strip()
    return val or (default or "")


def derive_date(source):
    """Best-guess DD-MM-YYYY from the earliest EXIF time across all depths."""
    matched, _ = find_depth_folders(source)
    times = []
    for folders in matched.values():
        for folder in folders:
            times += [t for _, t in gather_images(folder) if t]
    if not times:
        return datetime.now().strftime("%d-%m-%Y")
    return min(times).strftime("%d-%m-%Y")


def run_interactive(args):
    print("=" * 64)
    print(" CaRe photoquadrat organiser (v2)")
    print("=" * 64)

    source = args.source or prompt(
        "Source folder for this site (contains 15m / 5m / 1m subfolders)")
    source = os.path.expanduser(source.strip('"').strip("'"))
    if not os.path.isdir(source):
        sys.exit(f"Source folder not found: {source}")

    full_location = args.location or prompt(
        "Full location / island name (e.g. Lesvos)")
    if not full_location:
        sys.exit("A location name is required.")
    code = full_location[:4].upper()
    loc_folder = full_location.upper()

    site = args.site or prompt("Sampling site number (1, 2, 3 ...)")
    if not site.isdigit():
        sys.exit("Site must be a number.")

    date_str = args.date or prompt("Sampling date (DD-MM-YYYY)",
                                   derive_date(source))

    dest_root = args.dest or prompt(
        "Destination root folder (where LOCATION folders live)",
        os.path.dirname(os.path.abspath(source)))
    dest_root = os.path.expanduser(dest_root.strip('"').strip("'"))

    try:
        plan, summary, unknown = build_plan(
            source, code, site, dest_root, loc_folder, date_str)
    except ValueError as e:
        sys.exit("\nERROR: " + str(e))

    # Preview -------------------------------------------------------------
    print("\n" + "-" * 64)
    print("PREVIEW  (nothing has been written yet)")
    print("-" * 64)
    print(f"Location code : {code}   folder: {loc_folder}")
    print(f"Site          : {site}")
    print(f"Date          : {date_str}")
    print(f"Action        : {'MOVE' if MOVE_INSTEAD else 'COPY'} into {dest_root}")
    print("Depth folders detected:")
    for depth, count, used_time in summary:
        order_note = ("by shutter time" if used_time
                      else "by FILENAME (some photos lack EXIF time)")
        print(f"   {depth:>2} m-range : {count:>3} photo(s), numbered {order_note}")
    if unknown:
        print(f"Ignored (unrecognised) subfolders: {', '.join(unknown)}")
    print(f"\nTotal to write: {len(plan)} file(s). Examples:")
    for src, dst in plan[:3]:
        print(f"   {os.path.basename(src):28} ->  {os.path.relpath(dst, dest_root)}")

    if input("\nProceed? [y/N] ").strip().lower() != "y":
        sys.exit("Cancelled. No files written.")

    # Execute -------------------------------------------------------------
    written = 0
    for src, dst in plan:
        os.makedirs(os.path.dirname(dst), exist_ok=True)
        if os.path.exists(dst):
            print(f"  SKIP (exists): {os.path.relpath(dst, dest_root)}")
            continue
        if MOVE_INSTEAD:
            shutil.move(src, dst)
        else:
            shutil.copy2(src, dst)
        written += 1
    print(f"\nDone. {written} file(s) written under "
          f"{os.path.join(dest_root, loc_folder)}")
    print("Reminder: back up to external drive(s) + cloud, and update the "
          "metadata Excel file.")


def main():
    ap = argparse.ArgumentParser(description="CaRe photoquadrat organiser (v2)")
    ap.add_argument("--source", help="site folder containing 15m/5m/1m subfolders")
    ap.add_argument("--location", help="full location/island name, e.g. Lesvos")
    ap.add_argument("--site", help="sampling site number")
    ap.add_argument("--date", help="sampling date DD-MM-YYYY")
    ap.add_argument("--dest", help="destination root folder")
    args = ap.parse_args()
    run_interactive(args)


if __name__ == "__main__":
    main()
