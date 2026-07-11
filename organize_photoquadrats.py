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
import logging
import os
import re
import shutil
import subprocess
import sys
from datetime import datetime

# Console logger. Warnings/errors go to stderr so they stand out from the
# normal interactive prompts printed to stdout.
logging.basicConfig(
    level=logging.INFO,
    format="[%(levelname)s] %(message)s",
    stream=sys.stderr,
)
log = logging.getLogger("organize_photoquadrats")


def _pip_install(package):
    """Try a normal pip install; retry with --break-system-packages if needed."""
    base = [sys.executable, "-m", "pip", "install", package]
    try:
        subprocess.check_call(base)
        return True
    except subprocess.CalledProcessError:
        # Some Linux Pythons are "externally managed"; this flag allows install.
        log.info("Plain install of '%s' failed; retrying with "
                 "--break-system-packages...", package)
        try:
            subprocess.check_call(base + ["--break-system-packages"])
            return True
        except Exception as e:
            log.error("Failed to install '%s': %s", package, e)
            return False


def _ensure(package, import_name=None, required=True):
    """Import a package, pip-installing it automatically if it's missing."""
    import_name = import_name or package
    try:
        return __import__(import_name)
    except ImportError:
        log.info("'%s' is not installed -- installing it now "
                 "(this only happens once)...", package)
        if _pip_install(package):
            try:
                return __import__(import_name)
            except ImportError as e:
                log.error("'%s' installed but could not be imported: %s",
                          package, e)
        msg = (f"Could not auto-install '{package}'. "
               f"Please install it manually:  pip install {package}")
        if required:
            sys.exit(msg)
        log.warning(msg)
        return None


_ensure("pillow", "PIL")
from PIL import Image

# HEIC support (iPhone). Auto-installed like Pillow; treated as optional so the
# script still runs for non-HEIC photos if the install fails.
_pillow_heif = _ensure("pillow-heif", "pillow_heif", required=False)
if _pillow_heif is not None:
    try:
        _pillow_heif.register_heif_opener()
    except Exception as e:
        log.warning("pillow-heif is installed but could not register the HEIC "
                    "opener (%s); HEIC/HEIF photos may not be readable.", e)
else:
    log.warning("pillow-heif is not available; HEIC/HEIF (iPhone) photos will "
                "not be readable.")

# ---------------------------------------------------------------------------
# Settings you may want to tweak
# ---------------------------------------------------------------------------
MOVE_INSTEAD = False          # False = copy (safe, keeps originals); True = move
DEPTH_ORDER = ["15", "5", "0"]   # deepest-first, used for output ordering
IMAGE_EXTS = {".jpg", ".jpeg", ".png", ".tif", ".tiff", ".heic", ".heif"}
EXIF_IFD = 0x8769                 # pointer to the EXIF sub-IFD within IFD0
EXIF_DATETIME_ORIGINAL = 36867   # DateTimeOriginal  (lives in the EXIF sub-IFD)
EXIF_DATETIME_DIGITIZED = 36868  # DateTimeDigitized (lives in the EXIF sub-IFD)
EXIF_DATETIME = 306              # DateTime (IFD0; last-resort fallback)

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


def natural_key(s):
    """Sort key so 'IMG_2' comes before 'IMG_10' (numeric-aware, not ASCII)."""
    return [int(chunk) if chunk.isdigit() else chunk.lower()
            for chunk in re.split(r"(\d+)", s)]


def get_shutter_time(path):
    """Return a datetime from EXIF DateTimeOriginal, or None if unavailable."""
    try:
        with Image.open(path) as im:
            exif = im.getexif()
            # DateTimeOriginal/Digitized live in the EXIF sub-IFD, not IFD0, so
            # exif.get(36867) alone misses them for most cameras/phones.
            try:
                sub = exif.get_ifd(EXIF_IFD)
            except Exception:
                sub = {}
            raw = (sub.get(EXIF_DATETIME_ORIGINAL)
                   or sub.get(EXIF_DATETIME_DIGITIZED)
                   or exif.get(EXIF_DATETIME))
            if not raw:
                log.warning("No EXIF shutter time found for '%s'; this photo "
                            "will fall back to filename ordering.", path)
                return None
            try:
                return datetime.strptime(str(raw).strip(), "%Y:%m:%d %H:%M:%S")
            except ValueError:
                log.warning("EXIF timestamp %r for '%s' is not in the expected "
                            "'YYYY:MM:DD HH:MM:SS' format; ignoring it.",
                            str(raw).strip(), path)
                return None
    except FileNotFoundError:
        log.error("Could not read '%s': file not found.", path)
        return None
    except Exception as e:
        log.warning("Could not read EXIF time from '%s' (%s: %s).",
                    path, type(e).__name__, e)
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
    missing = sum(1 for _, t in images if t is None)
    if images:
        log.warning("%d of %d photo(s) lack a usable EXIF shutter time; "
                    "ordering this depth by FILENAME instead of shutter time.",
                    missing, len(images))
    return sorted(images, key=lambda pt: natural_key(os.path.basename(pt[0]))), False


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


def valid_date(s):
    """True if s is a real calendar date in DD-MM-YYYY form."""
    try:
        datetime.strptime(s.strip(), "%d-%m-%Y")
        return True
    except ValueError:
        return False


def derive_date(source):
    """Best-guess DD-MM-YYYY from the earliest EXIF time across all depths."""
    matched, _ = find_depth_folders(source)
    times = []
    for folders in matched.values():
        for folder in folders:
            times += [t for _, t in gather_images(folder) if t]
    if not times:
        log.warning("Could not derive the sampling date from EXIF data (no "
                    "photo had a usable shutter time); defaulting to today. "
                    "Please double-check the date at the prompt.")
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

    if args.date:
        date_str = args.date.strip()
        if not valid_date(date_str):
            sys.exit(f"--date '{date_str}' is not a valid DD-MM-YYYY date.")
    else:
        default_date = derive_date(source)
        while True:
            date_str = prompt("Sampling date (DD-MM-YYYY)", default_date)
            if valid_date(date_str):
                break
            print(f"  '{date_str}' is not a valid DD-MM-YYYY date -- please "
                  "try again (e.g. 26-05-2026).")

    dest_root = args.dest or prompt(
        "Destination root folder (where LOCATION folders live)",
        os.path.dirname(os.path.abspath(source)))
    dest_root = os.path.expanduser(dest_root.strip('"').strip("'"))

    try:
        plan, summary, unknown = build_plan(
            source, code, site, dest_root, loc_folder, date_str)
    except ValueError as e:
        sys.exit("\nERROR: " + str(e))

    # Warn if this site/date has already been organised before.
    site_dir = os.path.join(dest_root, loc_folder, f"{code}_{site}_{date_str}")
    already_populated = os.path.isdir(site_dir) and any(os.scandir(site_dir))
    if already_populated:
        log.warning("Destination already exists and is not empty: %s", site_dir)
        log.warning("Files whose names already exist there will be SKIPPED, "
                    "not overwritten.")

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
        if count == 0:
            print(f"   {depth:>2} m-range : (empty -- folder found but no images)")
            continue
        order_note = ("by shutter time" if used_time
                      else "by FILENAME (some photos lack EXIF time)")
        print(f"   {depth:>2} m-range : {count:>3} photo(s), numbered {order_note}")
    if unknown:
        print(f"Ignored (unrecognised) subfolders: {', '.join(unknown)}")
    print(f"\nTotal to write: {len(plan)} file(s). Examples:")
    for src, dst in plan[:3]:
        print(f"   {os.path.basename(src):28} ->  {os.path.relpath(dst, dest_root)}")

    if args.yes:
        print("\n--yes given: proceeding without confirmation.")
    elif input("\nProceed? [y/N] ").strip().lower() != "y":
        sys.exit("Cancelled. No files written.")

    # Execute -------------------------------------------------------------
    action = "move" if MOVE_INSTEAD else "copy"
    total = len(plan)
    written = skipped = failed = 0
    for i, (src, dst) in enumerate(plan, start=1):
        rel = os.path.relpath(dst, dest_root)
        try:
            os.makedirs(os.path.dirname(dst), exist_ok=True)
            if os.path.exists(dst):
                skipped += 1
                log.warning("Skipping (already exists): %s", rel)
                continue
            if MOVE_INSTEAD:
                shutil.move(src, dst)
            else:
                shutil.copy2(src, dst)
            written += 1
            # In-place progress line (overwritten each file).
            print(f"  {action.capitalize()}ing {i}/{total} ... {rel}",
                  end="\r", flush=True)
        except Exception as e:
            failed += 1
            log.error("Failed to %s '%s' -> '%s': %s", action, src, rel, e)
    print()  # end the progress line

    print(f"\nDone. {written} file(s) written"
          + (f", {skipped} skipped" if skipped else "")
          + (f", {failed} FAILED" if failed else "")
          + f" under {os.path.join(dest_root, loc_folder)}")
    if failed:
        log.warning("%d file(s) could not be written -- see the errors above.",
                    failed)
    print("Reminder: back up to external drive(s) + cloud, and update the "
          "metadata Excel file.")


def _pause():
    """Keep the console window open so users can read the output.

    Only pauses on an interactive console (e.g. double-clicked on Windows);
    does nothing when output is piped/redirected or run non-interactively.
    """
    try:
        if sys.stdin and sys.stdin.isatty():
            input("\nPress Enter to close...")
    except Exception:
        pass


def main():
    ap = argparse.ArgumentParser(
        description="CaRe photoquadrat organiser (v2)",
        epilog="Example (skip the prompts):\n"
               "  python organize_photoquadrats.py --source ./Site2 "
               "--location Lesvos --site 2 --date 26-05-2026 --yes",
        formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--source", help="site folder containing 15m/5m/1m subfolders")
    ap.add_argument("--location", help="full location/island name, e.g. Lesvos")
    ap.add_argument("--site", help="sampling site number")
    ap.add_argument("--date", help="sampling date DD-MM-YYYY")
    ap.add_argument("--dest", help="destination root folder")
    ap.add_argument("-y", "--yes", action="store_true",
                    help="skip the confirmation prompt (for repeat/automated use)")
    ap.add_argument("-v", "--verbose", action="store_true",
                    help="show extra (debug) logging")
    ap.add_argument("-q", "--quiet", action="store_true",
                    help="only show warnings and errors")
    args = ap.parse_args()

    if args.verbose:
        log.setLevel(logging.DEBUG)
    elif args.quiet:
        log.setLevel(logging.WARNING)

    try:
        run_interactive(args)
    except KeyboardInterrupt:
        print("\nCancelled by user. No further files written.")
        _pause()
    except SystemExit as e:
        # sys.exit("message") -- show the message before the window closes.
        if isinstance(e.code, str):
            print(e.code, file=sys.stderr)
            _pause()
            sys.exit(1)
        _pause()
        raise
    except Exception:
        log.exception("Unexpected error -- the run did not finish.")
        _pause()
        sys.exit(1)
    else:
        _pause()


if __name__ == "__main__":
    main()
