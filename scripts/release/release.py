"""Fail-closed verification, DMG creation and Apple notarization."""

import argparse
import hashlib
import json
import os
import plistlib
import re
import subprocess
from pathlib import Path
from tempfile import TemporaryDirectory

ROOT = Path(__file__).resolve().parents[2]
APP = ROOT / "dist/LumaAssistant.app"
DMG = ROOT / "dist/LumaAssistant-0.1.3-macOS-arm64.dmg"


def run(*args, capture=False):
    return subprocess.run(list(map(str, args)), check=True, text=True,
                          stdout=subprocess.PIPE if capture else None,
                          stderr=subprocess.STDOUT if capture else None).stdout


def macos_version(value: str) -> tuple[int, ...]:
    return tuple(map(int, value.split("."))) + (0,) * (2 - value.count("."))


def verify(distribution=True):
    info = plistlib.loads((APP / "Contents/Info.plist").read_bytes())
    expected = {"CFBundleIdentifier": "com.niclasrz.lumaassistant",
                "CFBundleShortVersionString": "0.1.3", "CFBundleVersion": "5"}
    for key, value in expected.items():
        if info.get(key) != value:
            raise RuntimeError(f"Incorrect bundle metadata: {key}")
    declared_minimum = macos_version(info["LSMinimumSystemVersion"])
    executable = APP / "Contents/MacOS/LumaAssistant"
    if run("lipo", "-archs", executable, capture=True).strip() != "arm64":
        raise RuntimeError("Main executable must be arm64")
    for file in (APP / "Contents").rglob("*"):
        if "qtvirtualkeyboard" in file.name.casefold():
            raise RuntimeError(f"Unexpected Qt Virtual Keyboard component: {file.name}")
        if file.name.startswith(("numba", "llvmlite", "libllvmlite")):
            raise RuntimeError(f"Unexpected JIT dependency in the hardened bundle: {file.name}")
        if not file.is_file() or file.is_symlink():
            continue
        with file.open("rb") as stream:
            magic = stream.read(4)
        if magic not in (b'\xcf\xfa\xed\xfe', b'\xfe\xed\xfa\xcf', b'\xca\xfe\xba\xbe',
                         b'\xbe\xba\xfe\xca', b'\xca\xfe\xba\xbf', b'\xbf\xba\xfe\xca'):
            continue
        if "arm64" not in run("lipo", "-archs", file, capture=True).split():
            raise RuntimeError(f"Native dependency lacks arm64: {file}")
        build = run("vtool", "-arch", "arm64", "-show-build", file, capture=True)
        for modern, legacy in re.findall(
            r"\bplatform\s+MACOS\s+minos\s+([\d.]+)|\bcmd LC_VERSION_MIN_MACOSX\s+cmdsize \d+\s+version\s+([\d.]+)",
            build,
        ):
            required = modern or legacy
            if macos_version(required) > declared_minimum:
                raise RuntimeError(f"{file.name} requires macOS {required}, above the declared bundle minimum")
        run("codesign", "--verify", "--strict", file)
    run("codesign", "--verify", "--deep", "--strict", "--verbose=2", APP)
    signature = run("codesign", "-dv", "--verbose=4", APP, capture=True)
    print(signature)
    if distribution:
        for required in ("Authority=Developer ID Application:", "TeamIdentifier=", "runtime", "Timestamp="):
            if required not in signature:
                raise RuntimeError(f"Missing signing property: {required}")
        if "TeamIdentifier=not set" in signature:
            raise RuntimeError("Missing signing team")
    run("codesign", "-d", "--entitlements", ":-", APP)


def dmg(local=False):
    verify(distribution=not local)
    identity = os.environ.get("LUMA_SIGNING_IDENTITY")
    if not local and (not identity or not identity.startswith("Developer ID Application: ")):
        raise RuntimeError("Set LUMA_SIGNING_IDENTITY to the valid Developer ID identity")
    evidence = ROOT / "build/release"
    evidence.mkdir(parents=True, exist_ok=True)
    with TemporaryDirectory(prefix="dmg-", dir=evidence) as temporary:
        staging = Path(temporary)
        # APFS can clone the verified bundle's data blocks during DMG staging.
        run("cp", "-cpR", APP, staging / "LumaAssistant.app")
        (staging / "Applications").symlink_to("/Applications")
        run("cp", "-R", ROOT / "scripts/release/licenses", staging / "licenses")
        run("cp", ROOT / "scripts/release/THIRD_PARTY_NOTICES.md", staging / "THIRD_PARTY_NOTICES.md")
        run("cp", ROOT / "LICENSE", staging / "LICENSE")
        run("hdiutil", "create", "-volname", "Luma Assistant", "-srcfolder", staging,
            "-format", "UDZO", "-ov", DMG)
    if not local:
        run("codesign", "--sign", identity, "--timestamp", DMG)
    print(f"DMG CREATED: {DMG}")


def notarize(artifact):
    profile = os.environ.get("LUMA_NOTARY_PROFILE", "luma-notary")
    result = json.loads(run("xcrun", "notarytool", "submit", artifact,
                            "--keychain-profile", profile, "--wait", "--output-format", "json", capture=True))
    evidence = ROOT / "build/release"
    evidence.mkdir(parents=True, exist_ok=True)
    (evidence / (artifact.name + ".notary.json")).write_text(json.dumps(result, indent=2))
    if result.get("status") != "Accepted":
        if result.get("id"):
            run("xcrun", "notarytool", "log", result["id"], "--keychain-profile", profile,
                evidence / (artifact.name + ".notary-log.json"))
        raise RuntimeError(f"Apple did not accept submission: {result.get('status')}")
    return result


def distribute():
    verify()
    archive = ROOT / "build/release/LumaAssistant.zip"
    run("ditto", "-c", "-k", "--keepParent", APP, archive)
    notarize(archive)
    run("xcrun", "stapler", "staple", APP)
    run("xcrun", "stapler", "validate", APP)
    dmg()
    notarize(DMG)
    run("xcrun", "stapler", "staple", DMG)
    run("xcrun", "stapler", "validate", DMG)
    run("spctl", "--assess", "--type", "execute", "--verbose=4", APP)
    verify()
    with DMG.open("rb") as stream:
        digest = hashlib.file_digest(stream, "sha256").hexdigest()
    DMG.with_suffix(".dmg.sha256").write_text(f"{digest}  {DMG.name}\n")
    print("NOTARIZED, STAPLED, GATEKEEPER_VERIFIED. Complete the manual runtime checklist before distribution.")


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("stage", choices=("verify", "dmg", "notarize"))
    parser.add_argument("--local", action="store_true", help="Allow an ad-hoc test artifact; never distribution-ready")
    args = parser.parse_args()
    if args.stage == "verify":
        verify(not args.local)
    elif args.stage == "dmg":
        dmg(args.local)
    else:
        if args.local:
            parser.error("Notarization requires Developer ID signing")
        distribute()
