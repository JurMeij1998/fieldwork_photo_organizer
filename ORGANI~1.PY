#!/usr/bin/env python3
"""
organize_photoquadrats.py  --  CaRe field photo organiser (v1)
================================================================

Automates end-of-day organisation of photoquadrat images according to the
CaRe Field Guidelines.

WHAT IT DOES
------------
1. Reads every image in a source folder (one dive SITE per run).
2. Sorts the images by the EXIF "DateTimeOriginal" tag (the real shutter time,
   which survives copying off the SD card -- unlike the file's created date).
3. Splits the images into depth groups of 18, deepest first:
       18 photos  -> [15]
       36 photos  -> [15, 5]
       54 photos  -> [15, 5, 0]
   (0-1 m is often omitted on offshore/boat dives, hence 36 is valid.)
4. Renames each photo   LOCATION_SITE_DEPTH_PHOTO   (e.g. LESV_2_15_3.jpg)
5. Builds / reuses the folder structure and copies the renamed files in:
       <DEST>/LESVOS/LESV_2_26-05-2026/15/LESV_2_15_1.jpg ...
                                       /5/ ...
                                       /0/ ...

v1 RULES (kept deliberately strict / simple)
--------------------------------------------
* Dummy photos and excess shots must be removed by the diver BEFORE running.
  The script requires the count to be exactly 18, 36, or 54. Anything else is
  rejected with an explanation.
* Files are COPIED, not moved -- the source folder stays intact as your raw
  backup (as the guidelines recommend). Set MOVE_INSTEAD = True to move.
* Nothing is written until you review a preview and type 'y' to confirm.

REQUIREMENTS
------------
    pip install pillow
(Pillow reads EXIF. For iPhone/HEIC photos also: pip install pillow-heif)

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
PHOTOS_PER_DEPTH = 18         # protocol minimum = analysis set size
DEPTH_ORDER = [15, 5, 0]      # deepest first; folders named "15", "5", "0"
IMAGE_EXTS = {".jpg", ".jpeg", ".png", ".tif", ".tiff", ".heic", ".heif"}
EXIF_DATETIME_ORIGINAL = 36867   # EXIF tag id for DateTimeOriginal

# ---------------------------------------------------------------------------
# EXIF helpers
# ---------------------------------------------------------------------------
def get_shutter_time(path):
    """Return a datetime from EXIF DateTimeOriginal, or None if unavailable."""
    try:
        with Image.open(path) as im:
            exif = im.getexif()
            raw = exif.get(EXIF_DATETIME_ORIGINAL)
            if not raw:
                # Some cameras only fill the base DateTime (306); try that.
                raw = exif.get(306)
            if not raw:
                return None
            # EXIF format: "YYYY:MM:DD HH:MM:SS"
            return datetime.strptime(str(raw).strip(), "%Y:%m:%d %H:%M:%S")
    except Exception:
        return None


def gather_images(folder):
    """Return list of (path, shutter_time) for all images in folder."""
    entries = []
    for name in os.listdir(folder):
        full = os.path.join(folder, name)
        if not os.path.isfile(full):
            continue
        if os.path.splitext(name)[1].lower() not in IMAGE_EXTS:
            continue
        entries.append((full, get_shutter_time(full)))
    return entries


# ---------------------------------------------------------------------------
# Core planning logic
# ---------------------------------------------------------------------------
def build_plan(images, location_code, site, dest_root, location_folder, date_str):
    """
    Given a list of (path, time), return a list of copy operations:
        [(src_path, dest_path, new_name), ...]
    Raises ValueError with a clear message if the batch is invalid.
    """
    n = len(images)
    if n == 0:
        raise ValueError("No images found in the source folder.")

    if n % PHOTOS_PER_DEPTH != 0 or n // PHOTOS_PER_DEPTH not in (1, 2, 3):
        raise ValueError(
            f"Found {n} photos. v1 requires exactly {PHOTOS_PER_DEPTH}, "
            f"{2*PHOTOS_PER_DEPTH}, or {3*PHOTOS_PER_DEPTH} photos "
            "(one clean set of 18 per depth range).\n"
            "  -> Remove dummy photos and any excess shots first, then re-run.\n"
            "     (Keep only the 18 photoquadrats you want archived per depth.)"
        )

    # Every image must have a usable shutter time, or ordering is unreliable.
    missing = [p for p, t in images if t is None]
    if missing:
        raise ValueError(
            "These files have no readable EXIF shutter time, so they cannot be "
            "ordered by depth reliably:\n  " + "\n  ".join(
                os.path.basename(m) for m in missing)
            + "\n  -> Check the camera's date/time settings, or remove these files."
        )

    ordered = sorted(images, key=lambda pt: pt[1])
    num_depths = n // PHOTOS_PER_DEPTH
    depths = DEPTH_ORDER[:num_depths]     # deepest-first

    site_folder = f"{location_code}_{site}_{date_str}"
    plan = []
    idx = 0
    for depth in depths:
        for photo_num in range(1, PHOTOS_PER_DEPTH + 1):
            src, _ = ordered[idx]
            ext = os.path.splitext(src)[1].lower()
            if ext == ".jpeg":
                ext = ".jpg"
            new_name = f"{location_code}_{site}_{depth}_{photo_num}{ext}"
            dest_dir = os.path.join(dest_root, location_folder, site_folder, str(depth))
            plan.append((src, os.path.join(dest_dir, new_name), new_name))
            idx += 1
    return plan, depths


# ---------------------------------------------------------------------------
# Interactive prompts
# ---------------------------------------------------------------------------
def prompt(text, default=None):
    suffix = f" [{default}]" if default else ""
    val = input(f"{text}{suffix}: ").strip()
    return val or (default or "")


def derive_date(images):
    """Best-guess DD-MM-YYYY from the earliest EXIF time."""
    times = [t for _, t in images if t]
    if not times:
        return datetime.now().strftime("%d-%m-%Y")
    return min(times).strftime("%d-%m-%Y")


def run_interactive(args):
    print("=" * 64)
    print(" CaRe photoquadrat organiser (v1)")
    print("=" * 64)

    source = args.source or prompt("Source folder with today's photos")
    source = os.path.expanduser(source.strip('"').strip("'"))
    if not os.path.isdir(source):
        sys.exit(f"Source folder not found: {source}")

    images = gather_images(source)
    if not images:
        sys.exit("No images found in that folder.")
    print(f"\nFound {len(images)} image(s).")

    full_location = args.location or prompt(
        "Full location / island name (e.g. Lesvos)")
    if not full_location:
        sys.exit("A location name is required.")
    location_code = full_location[:4].upper()
    location_folder = full_location.upper()

    site = args.site or prompt("Sampling site number (1, 2, 3 ...)")
    if not site.isdigit():
        sys.exit("Site must be a number.")

    default_date = derive_date(images)
    date_str = args.date or prompt("Sampling date (DD-MM-YYYY)", default_date)

    dest_root = args.dest or prompt(
        "Destination root folder (where LOCATION folders live)",
        os.path.dirname(os.path.abspath(source)))
    dest_root = os.path.expanduser(dest_root.strip('"').strip("'"))

    try:
        plan, depths = build_plan(images, location_code, site,
                                  dest_root, location_folder, date_str)
    except ValueError as e:
        sys.exit("\nERROR: " + str(e))

    # Preview -------------------------------------------------------------
    print("\n" + "-" * 64)
    print("PREVIEW  (nothing has been written yet)")
    print("-" * 64)
    print(f"Location code : {location_code}   folder: {location_folder}")
    print(f"Site          : {site}")
    print(f"Date          : {date_str}")
    print(f"Depth ranges  : {', '.join(str(d) for d in depths)} "
          f"({len(depths)} x {PHOTOS_PER_DEPTH} = {len(plan)} photos)")
    print(f"Action        : {'MOVE' if MOVE_INSTEAD else 'COPY'} into {dest_root}")
    print()
    for src, dst, _ in plan[:3]:
        print(f"  {os.path.basename(src):28} ->  "
              f"{os.path.relpath(dst, dest_root)}")
    print(f"  ... ({len(plan)} files total)")

    if input("\nProceed? [y/N] ").strip().lower() != "y":
        sys.exit("Cancelled. No files written.")

    # Execute -------------------------------------------------------------
    written = 0
    for src, dst, _ in plan:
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
          f"{os.path.join(dest_root, location_folder)}")
    print("Reminder: back up to external drive(s) + cloud, and update the "
          "metadata Excel file.")


def main():
    ap = argparse.ArgumentParser(description="CaRe photoquadrat organiser (v1)")
    ap.add_argument("--source", help="folder with today's photos")
    ap.add_argument("--location", help="full location/island name, e.g. Lesvos")
    ap.add_argument("--site", help="sampling site number")
    ap.add_argument("--date", help="sampling date DD-MM-YYYY")
    ap.add_argument("--dest", help="destination root folder")
    args = ap.parse_args()
    run_interactive(args)


if __name__ == "__main__":
    main()
