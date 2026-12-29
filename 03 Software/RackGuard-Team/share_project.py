"""Make a fresh handoff of the current app, code and Windows runtime."""

import argparse
import os
import re
import tempfile
from pathlib import Path
from zipfile import ZIP_DEFLATED, ZIP_STORED, ZipFile


PROJECT = Path(__file__).resolve().parents[2]
FOLDERS = ("01 Project Documents", "02 Hardware and Firmware", "03 Software", "04 Demo")
GRAFANA_ASSETS = PROJECT / "03 Software/RackGuard-Team/native/grafana/public/build"
ROOT_FILES = ("START HERE.txt", "Make Team ZIP.cmd", ".gitignore", "README.md")
GENERATED_DIRS = {".dart_tool", ".git", ".gradle", ".idea", ".kotlin", ".vscode",
                  "__pycache__", "build", "data", "debug-output", "node_modules"}
PRIVATE_FILES = {"config.h", "firebase-admin.json", "firebase-defines.json", "firebase.xml",
                 "google-services.json", "key.properties", "local.properties", "passwd"}
PRIVATE_SUFFIXES = {".db", ".jks", ".key", ".keystore", ".log", ".p12", ".pfx", ".pyc",
                    ".sqlite", ".sqlite3", ".zip"}
STORED_SUFFIXES = {".apk", ".gz", ".jar", ".jpg", ".pdf", ".png", ".woff", ".woff2"}
TEXT_SUFFIXES = {".cmd", ".cpp", ".dart", ".h", ".ino", ".json", ".md", ".ps1", ".py",
                 ".txt", ".xml", ".yaml", ".yml"}
SECRET_PATTERN = re.compile(
    rb"\b(?:\d{8,13}:[A-Za-z0-9_-]{30,}|AIza[A-Za-z0-9_-]{30,}|"
    rb"AQ\.[A-Za-z0-9_~+/=-]{24,}|sk-ant-[A-Za-z0-9_-]{20,}|sk-proj-[A-Za-z0-9_-]{20,})"
    rb"|-----BEGIN (?:[A-Z]+ )?PRIVATE KEY-----"
    rb'|["\x27]private_key["\x27]\s*:\s*["\x27](?!["\x27])',
    re.IGNORECASE,
)


def skip(file, relative, apk):
    name = file.name.lower()
    if file.suffix.lower() == ".apk":
        return file != apk
    if name in PRIVATE_FILES or file.suffix.lower() in PRIVATE_SUFFIXES or name.endswith(".local"):
        return True
    if (name.startswith(".env") and name != ".env.example") or name.endswith(".env"):
        return True
    bundled = ("runtime", "native", "deps")
    if file.suffix.lower() in {".pem", ".crt", ".cer"} and not any(part in bundled for part in relative.parts):
        return True
    return name.startswith(("service-account", "firebase-adminsdk"))


def project_files(apk):
    for name in ROOT_FILES:
        yield PROJECT / name
    for name in FOLDERS:
        for directory, dirs, files in os.walk(PROJECT / name):
            folder = Path(directory)
            dirs[:] = sorted(child for child in dirs
                             if (child.lower() not in GENERATED_DIRS or
                                 folder / child == GRAFANA_ASSETS)
                             and not (folder / child).is_symlink()
                             and not (folder / child).is_junction())
            for entry in sorted(files):
                file = folder / entry
                relative = file.relative_to(PROJECT)
                if file.is_symlink() or skip(file, relative, apk):
                    continue
                if (file.suffix.lower() in TEXT_SUFFIXES and
                    not {"deps", "native", "runtime", "Drivers"}.intersection(relative.parts) and
                    SECRET_PATTERN.search(file.read_bytes())):
                    raise ValueError(f"Review possible private credentials in {relative}")
                yield file


def make_zip(output=None):
    if not (GRAFANA_ASSETS / "assets-manifest.json").is_file():
        raise ValueError("Grafana frontend assets are missing. Restore native/grafana/public/build.")
    apks = list((PROJECT / "04 Demo").glob("RackGuard-*.apk"))
    if len(apks) != 1:
        raise ValueError("Keep one current RackGuard APK in 04 Demo before exporting.")
    output = (output or PROJECT.parent / "RackGuard-Team.zip").resolve()
    if output.suffix.lower() != ".zip" or output.is_relative_to(PROJECT):
        raise ValueError("Choose a .zip path outside the project folder.")
    with tempfile.NamedTemporaryFile(prefix=".rackguard-share-", suffix=".tmp", dir=output.parent, delete=False) as temp:
        pending = Path(temp.name)
    try:
        with ZipFile(pending, "w", compression=ZIP_DEFLATED, compresslevel=1) as archive:
            for file in project_files(apks[0]):
                entry = f"{PROJECT.name}/{file.relative_to(PROJECT).as_posix()}"
                compression = ZIP_STORED if file.suffix.lower() in STORED_SUFFIXES else ZIP_DEFLATED
                archive.write(file, entry, compress_type=compression)
        with ZipFile(pending) as archive:
            if archive.testzip() is not None:
                raise ValueError("The ZIP could not be verified.")
            print(f"Verified {len(archive.infolist()):,} files.")
        pending.replace(output)
    finally:
        pending.unlink(missing_ok=True)
    print(f"Ready to send: {output}")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, help="Optional ZIP path outside the project folder")
    args = parser.parse_args()
    try:
        make_zip(args.output)
    except (OSError, ValueError) as error:
        raise SystemExit(f"ZIP was not updated. {error}") from None
