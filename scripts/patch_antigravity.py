#!/usr/bin/env python3
"""
Antigravity Pure — Version-resilient 4-byte patcher to unlock JSON Custom Main Agents.

Unlocks `newAgentsCustomization(true)` inside `customizations.init` in Antigravity's
`language_server` and `agy` CLI binaries by dynamically parsing Go's embedded
`gopclntab` symbol table (zero hardcoded offsets).

Supports:
  - macOS Mach-O 64-bit (arm64 & x86_64) with automatic entitlement-preserving ad-hoc codesign
  - Linux ELF 64-bit (x86_64 & arm64)

All replacements use atomic rename (`os.replace`) so running processes are never corrupted
or killed mid-execution, and full originals are backed up under:
  ~/.gemini/config/agents/pure/backups/
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import platform
import shutil
import stat
import struct
import subprocess
import sys
import tempfile
import time
from pathlib import Path
from typing import Optional, Tuple

BACKUP_DIR = Path.home() / ".gemini" / "config" / "agents" / "pure" / "backups"

# ARM64 instructions
ARM64_MOV_X0_XZR = 0xAA1F03E0  # mov x0, xzr (allowJSON = false)
ARM64_MOV_W0_WZR = 0x2A1F03E0  # mov w0, wzr (allowJSON = false)
ARM64_MOV_X0_1 = 0xD2800020    # mov x0, #1  (allowJSON = true)

# x86_64 instructions
X64_XOR_EAX_EAX = b"\x31\xc0"  # xor eax, eax (allowJSON = false)
X64_MOV_AL_1 = b"\xb0\x01"     # mov al, 1    (allowJSON = true)


def sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as f:
        for chunk in iter(lambda: f.read(1024 * 1024), b""):
            h.update(chunk)
    return h.hexdigest()


def discover_binaries() -> list[Path]:
    candidates: list[Path] = []
    system = platform.system()

    if system == "Darwin":
        candidates.extend([
            Path("/Applications/Antigravity.app/Contents/Resources/bin/language_server"),
            Path.home() / "Applications/Antigravity.app/Contents/Resources/bin/language_server",
        ])
    elif system == "Linux":
        candidates.extend([
            Path("/opt/Antigravity/resources/bin/language_server"),
            Path("/usr/share/antigravity/resources/bin/language_server"),
            Path.home() / ".local/share/antigravity/resources/bin/language_server",
        ])

    # CLI (`agy`)
    agy_which = shutil.which("agy")
    if agy_which:
        candidates.append(Path(agy_which))
    candidates.extend([
        Path.home() / ".local/bin/agy",
        Path("/usr/local/bin/agy"),
    ])

    seen: set[Path] = set()
    found: list[Path] = []
    for p in candidates:
        try:
            if not p.exists():
                continue
            rp = p.resolve()
            if rp.is_file() and rp not in seen:
                seen.add(rp)
                found.append(rp)
        except OSError:
            continue
    return found


def parse_binary_sections(data: bytes) -> Tuple[str, str, dict[str, Tuple[int, int, int]]]:
    """Return (fmt, arch, sections_map[name] = (va, size, file_offset))."""
    magic4 = struct.unpack_from("<I", data, 0)[0]

    # Mach-O 64-bit little-endian
    if magic4 == 0xFEEDFACF:
        _, cputype, _, _, ncmds, _, _, _ = struct.unpack_from("<IIIIIIII", data, 0)
        if cputype == 0x0100000C:
            arch = "arm64"
        elif cputype == 0x01000007:
            arch = "x86_64"
        else:
            raise RuntimeError(f"Unsupported Mach-O cputype: {hex(cputype)}")

        sections: dict[str, Tuple[int, int, int]] = {}
        off = 32
        for _ in range(ncmds):
            cmd, cmdsize = struct.unpack_from("<II", data, off)
            if cmd == 0x19:  # LC_SEGMENT_64
                nsects = struct.unpack_from("<I", data, off + 64)[0]
                sect_off = off + 72
                for _ in range(nsects):
                    sname, sgname, addr, size, foff = struct.unpack_from("<16s16sQQI", data, sect_off)
                    sname_str = sname.rstrip(b"\x00").decode("ascii", errors="ignore")
                    sections[sname_str] = (addr, size, foff)
                    sect_off += 80
            off += cmdsize
        return "macho", arch, sections

    # ELF 64-bit little-endian
    if data[:4] == b"\x7fELF" and data[4] == 2 and data[5] == 1:
        e_machine = struct.unpack_from("<H", data, 18)[0]
        if e_machine == 0xB7:
            arch = "arm64"
        elif e_machine == 0x3E:
            arch = "x86_64"
        else:
            raise RuntimeError(f"Unsupported ELF e_machine: {hex(e_machine)}")

        e_shoff = struct.unpack_from("<Q", data, 40)[0]
        e_shentsize, e_shnum, e_shstrndx = struct.unpack_from("<HHH", data, 58)
        shstr_off = struct.unpack_from("<Q", data, e_shoff + e_shstrndx * e_shentsize + 24)[0]
        shstr_sz = struct.unpack_from("<Q", data, e_shoff + e_shstrndx * e_shentsize + 32)[0]
        shstr = data[shstr_off:shstr_off + shstr_sz]

        sections = {}
        for i in range(e_shnum):
            sh = e_shoff + i * e_shentsize
            sh_name, _, _, sh_addr, sh_offset, sh_size = struct.unpack_from("<IIQQQQ", data, sh)
            end = shstr.find(b"\x00", sh_name)
            name = shstr[sh_name:end].decode("ascii", errors="ignore")
            sections[name] = (sh_addr, sh_size, sh_offset)
        return "elf", arch, sections

    raise RuntimeError("Unsupported binary format (expected 64-bit Mach-O or ELF)")


def find_patch_site(data: bytes) -> dict:
    """Locate the allowJSON=false instruction before `newAgentsCustomization` in `customizations.init`."""
    fmt, arch, sections = parse_binary_sections(data)

    text_key = "__text" if "__text" in sections else ".text"
    if text_key not in sections:
        raise RuntimeError("Could not find text section")
    text_addr, text_size, text_foff = sections[text_key]

    pcln_keys = [k for k in sections if "gopcln" in k]
    if not pcln_keys:
        raise RuntimeError("Could not find gopclntab section")
    _, pc_size, pc_foff = sections[pcln_keys[0]]
    pc = data[pc_foff:pc_foff + pc_size]

    magic = struct.unpack_from("<I", pc, 0)[0]
    if magic != 0xFFFFFFF1:
        raise RuntimeError(f"Unsupported Go pclntab magic: {hex(magic)} (expected 0xfffffff1 / Go 1.20+)")

    nfunc, _, _, funcname_off, _, _, _, pcln_off = struct.unpack_from("<QQQQQQQQ", pc, 8)
    first_entryoff = struct.unpack_from("<I", pc, pcln_off)[0]
    base = text_addr - first_entryoff

    target_va: Optional[int] = None
    init_va: Optional[int] = None
    init_end_va: Optional[int] = None

    for i in range(nfunc):
        entryoff, funcoff = struct.unpack_from("<II", pc, pcln_off + i * 8)
        _, nameoff = struct.unpack_from("<Ii", pc, pcln_off + funcoff)
        end = pc.find(b"\x00", funcname_off + nameoff)
        name = pc[funcname_off + nameoff:end].decode("utf-8", errors="replace")
        if name.endswith("customizations/customizations.newAgentsCustomization"):
            target_va = base + entryoff
        elif name.endswith("customizations/customizations.init"):
            init_va = base + entryoff
            if i + 1 < nfunc:
                next_entry = struct.unpack_from("<I", pc, pcln_off + (i + 1) * 8)[0]
                init_end_va = base + next_entry
            else:
                init_end_va = init_va + 0x2000

    if target_va is None or init_va is None or init_end_va is None:
        raise RuntimeError("Could not locate customizations.init or customizations.newAgentsCustomization")

    init_foff = text_foff + (init_va - text_addr)
    init_len = min(init_end_va - init_va, 0x4000)

    if arch == "arm64":
        for d in range(4, init_len, 4):
            insn = struct.unpack_from("<I", data, init_foff + d)[0]
            if (insn & 0xFC000000) == 0x94000000:  # BL imm26
                imm26 = insn & 0x03FFFFFF
                if imm26 & 0x02000000:
                    imm26 -= 0x04000000
                pc_va = init_va + d
                if pc_va + (imm26 << 2) == target_va:
                    patch_foff = init_foff + d - 4
                    cur_insn = struct.unpack_from("<I", data, patch_foff)[0]
                    if cur_insn in (ARM64_MOV_X0_XZR, ARM64_MOV_W0_WZR):
                        state = "unpatched"
                    elif cur_insn == ARM64_MOV_X0_1:
                        state = "patched"
                    else:
                        raise RuntimeError(
                            f"Unexpected ARM64 instruction before BL newAgentsCustomization: 0x{cur_insn:08x}"
                        )
                    return {
                        "fmt": fmt,
                        "arch": arch,
                        "offset": patch_foff,
                        "va": pc_va - 4,
                        "state": state,
                        "current_bytes": struct.pack("<I", cur_insn),
                        "patched_bytes": struct.pack("<I", ARM64_MOV_X0_1),
                    }
        raise RuntimeError("BL customizations.newAgentsCustomization not found inside customizations.init")

    if arch == "x86_64":
        chunk = data[init_foff:init_foff + init_len]
        for d in range(2, len(chunk) - 5):
            if chunk[d] == 0xE8:  # CALL rel32
                rel32 = struct.unpack_from("<i", chunk, d + 1)[0]
                pc_va = init_va + d
                if pc_va + 5 + rel32 == target_va:
                    patch_foff = init_foff + d - 2
                    cur_bytes = data[patch_foff:patch_foff + 2]
                    if cur_bytes == X64_XOR_EAX_EAX:
                        state = "unpatched"
                    elif cur_bytes == X64_MOV_AL_1:
                        state = "patched"
                    else:
                        raise RuntimeError(
                            f"Unexpected x86_64 bytes before CALL newAgentsCustomization: {cur_bytes.hex()}"
                        )
                    return {
                        "fmt": fmt,
                        "arch": arch,
                        "offset": patch_foff,
                        "va": pc_va - 2,
                        "state": state,
                        "current_bytes": cur_bytes,
                        "patched_bytes": X64_MOV_AL_1,
                    }
        raise RuntimeError("CALL customizations.newAgentsCustomization not found inside customizations.init")

    raise RuntimeError(f"Unsupported arch: {arch}")


def backup_key_for(target: Path) -> str:
    h = hashlib.sha256(str(target).encode("utf-8")).hexdigest()[:10]
    return f"{target.name}-{h}"


def codesign_macho(original_path: Path, temp_path: Path) -> None:
    """Ad-hoc sign Mach-O binary while preserving original entitlements (e.g. allow-jit)."""
    ent_path: Optional[Path] = None
    try:
        res = subprocess.run(
            ["codesign", "-d", "--entitlements", ":-", str(original_path)],
            capture_output=True,
            check=False,
        )
        if res.returncode == 0 and res.stdout.strip().startswith(b"<?xml"):
            fd, ent_str = tempfile.mkstemp(prefix="pure-ent-", suffix=".plist")
            with os.fdopen(fd, "wb") as ef:
                ef.write(res.stdout)
            ent_path = Path(ent_str)

        cmd = ["codesign", "--force", "--sign", "-"]
        if ent_path is not None:
            cmd.extend(["--entitlements", str(ent_path)])
        cmd.append(str(temp_path))
        subprocess.run(cmd, check=True, capture_output=True)
        subprocess.run(["codesign", "--verify", str(temp_path)], check=True, capture_output=True)
    finally:
        if ent_path is not None and ent_path.exists():
            ent_path.unlink(missing_ok=True)


def patch_binary(target: Path) -> str:
    data = target.read_bytes()
    info = find_patch_site(data)

    if info["state"] == "patched":
        print(f"[OK] Already patched: {target} ({info['arch']} @0x{info['offset']:x})")
        return "already_patched"

    BACKUP_DIR.mkdir(parents=True, exist_ok=True)
    key = backup_key_for(target)
    backup_bin = BACKUP_DIR / f"{key}.orig"
    backup_meta = BACKUP_DIR / f"{key}.meta.json"

    orig_sha = sha256_file(target)
    # Save original unpatched backup (refreshed automatically when Antigravity updates)
    shutil.copy2(target, backup_bin)

    # Create patched sibling temp file for atomic swap (safe even while binary is running!)
    fd, tmp_str = tempfile.mkstemp(prefix=f".{target.name}.pure.", dir=str(target.parent))
    tmp_path = Path(tmp_str)
    try:
        os.close(fd)
        st = target.stat()
        patched = bytearray(data)
        off = info["offset"]
        new_bytes = info["patched_bytes"]
        patched[off:off + len(new_bytes)] = new_bytes
        tmp_path.write_bytes(patched)
        os.chmod(tmp_path, stat.S_IMODE(st.st_mode))

        if info["fmt"] == "macho" and platform.system() == "Darwin":
            codesign_macho(target, tmp_path)

        patched_sha = sha256_file(tmp_path)
        os.replace(tmp_path, target)
    except Exception:
        tmp_path.unlink(missing_ok=True)
        raise

    meta = {
        "path": str(target),
        "arch": info["arch"],
        "fmt": info["fmt"],
        "offset": info["offset"],
        "orig_sha256": orig_sha,
        "patched_sha256": patched_sha,
        "orig_bytes_hex": info["current_bytes"].hex(),
        "patched_bytes_hex": new_bytes.hex(),
        "backup_file": str(backup_bin),
        "patched_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
    }
    backup_meta.write_text(json.dumps(meta, indent=2) + "\n", encoding="utf-8")

    print(
        f"[OK] Patched {target} ({info['arch']} @0x{info['offset']:x}: "
        f"{info['current_bytes'].hex()} -> {new_bytes.hex()})"
    )
    print(f"     Original backup saved -> {backup_bin}")
    return "patched"


def unpatch_all() -> int:
    if not BACKUP_DIR.exists():
        print("[INFO] No patch backups found.")
        return 0

    metas = sorted(BACKUP_DIR.glob("*.meta.json"))
    if not metas:
        print("[INFO] No patch metadata found.")
        return 0

    restored = 0
    for meta_path in metas:
        meta = json.loads(meta_path.read_text(encoding="utf-8"))
        target = Path(meta["path"])
        backup_bin = Path(meta["backup_file"])

        if not target.exists():
            print(f"[INFO] Target no longer exists, skipping: {target}")
            continue

        cur_sha = sha256_file(target)
        if cur_sha == meta["orig_sha256"]:
            print(f"[OK] Already original: {target}")
            continue

        if cur_sha != meta["patched_sha256"]:
            # Check if Antigravity auto-updated to a fresh official binary
            try:
                st = find_patch_site(target.read_bytes())["state"]
                if st == "unpatched":
                    print(f"[INFO] {target} was already updated to a newer unpatched version; leaving untouched.")
                    continue
            except Exception:
                pass
            print(f"[WARN] {target} hash changed since patching; skipping automatic restore for safety.")
            continue

        if not backup_bin.exists():
            print(f"[ERROR] Backup missing for {target}: {backup_bin}", file=sys.stderr)
            continue

        if sha256_file(backup_bin) != meta["orig_sha256"]:
            print(f"[ERROR] Backup integrity check failed for {backup_bin}", file=sys.stderr)
            continue

        fd, tmp_str = tempfile.mkstemp(prefix=f".{target.name}.restore.", dir=str(target.parent))
        tmp_path = Path(tmp_str)
        try:
            os.close(fd)
            shutil.copy2(backup_bin, tmp_path)
            os.replace(tmp_path, target)
        except Exception:
            tmp_path.unlink(missing_ok=True)
            raise

        print(f"[OK] Restored original binary -> {target}")
        restored += 1

    return restored


def status_binaries(targets: list[Path]) -> int:
    if not targets:
        print("[WARN] No Antigravity binaries found.")
        return 1

    all_patched = True
    for t in targets:
        try:
            info = find_patch_site(t.read_bytes())
            label = "PATCHED" if info["state"] == "patched" else "UNPATCHED"
            if info["state"] != "patched":
                all_patched = False
            print(f"[{label:9s}] {t} ({info['arch']} @0x{info['offset']:x})")
        except Exception as e:
            all_patched = False
            print(f"[ERROR    ] {t}: {e}")
    return 0 if all_patched else 2


def main() -> int:
    parser = argparse.ArgumentParser(description="Patch Antigravity binaries to unlock JSON Custom Main Agents")
    parser.add_argument("action", choices=["patch", "unpatch", "status"], nargs="?", default="patch")
    parser.add_argument("--target", action="append", default=[], help="Explicit binary path (repeatable)")
    args = parser.parse_args()

    if args.action == "unpatch":
        unpatch_all()
        return 0

    targets = [Path(t).resolve() for t in args.target] if args.target else discover_binaries()
    if args.action == "status":
        return status_binaries(targets)

    if not targets:
        print("[ERROR] Could not find Antigravity language_server or agy binary.", file=sys.stderr)
        print("        Pass --target /path/to/language_server explicitly.", file=sys.stderr)
        return 1

    errors = 0
    for t in targets:
        try:
            patch_binary(t)
        except PermissionError:
            print(f"[ERROR] Permission denied patching {t} (try with sudo or fix ownership).", file=sys.stderr)
            errors += 1
        except Exception as e:
            print(f"[ERROR] Failed to patch {t}: {e}", file=sys.stderr)
            errors += 1
    return 1 if errors else 0


if __name__ == "__main__":
    sys.exit(main())
