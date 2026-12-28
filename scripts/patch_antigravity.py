#!/usr/bin/env python3
"""
Antigravity Pure — Version-resilient binary patcher & doctor for JSON Custom Main Agents.

Unlocks `newAgentsCustomization(true)` inside `customizations.init` in Antigravity's
`language_server` and `agy` CLI binaries by dynamically parsing Go's embedded
`gopclntab` symbol table (zero hardcoded offsets).

Supports:
  - macOS Mach-O 64-bit (arm64 & x86_64) with identifier- & entitlement-preserving ad-hoc codesign
  - Linux ELF 64-bit (x86_64 & arm64) with Go 1.20+ `pcHeader.textStart` support
  - Windows PE32+ 64-bit (x86_64 & arm64) with running-executable hot-swap & stale cleanup

All replacements use atomic rename (`os.replace`, plus same-volume stale swap on Windows when
the executable is locked by a running process) so running processes are never corrupted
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
from typing import Any, Optional, Tuple

AGENTS_ROOT = Path.home() / ".gemini" / "config" / "agents"
AGENT_DIR = AGENTS_ROOT / "pure"
BACKUP_DIR = AGENT_DIR / "backups"
CONFIG_PATH = Path.home() / ".gemini" / "config" / "config.json"
REPO_AGENTS_DIR = Path(__file__).resolve().parent.parent / "agents"
REPO_AGENT_JSON = REPO_AGENTS_DIR / "pure" / "agent.json"

# Maximum scan size for customizations.init (guards against corrupted tables without capping normal funcs)
MAX_INIT_SCAN_LEN = 0x100000

# ARM64 instructions (A64 little-endian)
ARM64_MOV_X0_XZR = 0xAA1F03E0  # mov x0, xzr (allowJSON = false)
ARM64_MOV_W0_WZR = 0x2A1F03E0  # mov w0, wzr (allowJSON = false)
ARM64_MOVZ_X0_0 = 0xD2800000   # movz x0, #0 (allowJSON = false)
ARM64_MOVZ_W0_0 = 0x52800000   # movz w0, #0 (allowJSON = false)
ARM64_MOV_X0_1 = 0xD2800020    # movz x0, #1 (allowJSON = true)
ARM64_MOV_W0_1 = 0x52800020    # movz w0, #1 (allowJSON = true)

ARM64_UNPATCHED_TO_PATCHED = {
    ARM64_MOV_X0_XZR: ARM64_MOV_X0_1,
    ARM64_MOV_W0_WZR: ARM64_MOV_W0_1,
    ARM64_MOVZ_X0_0: ARM64_MOV_X0_1,
    ARM64_MOVZ_W0_0: ARM64_MOV_W0_1,
}
ARM64_PATCHED_INSNS = (ARM64_MOV_X0_1, ARM64_MOV_W0_1)

# x86_64 instructions (Go ABIInternal passes bool arg0 in RAX/EAX/AL)
X64_XOR_EAX_EAX_31 = b"\x31\xc0"        # xor eax, eax (allowJSON = false)
X64_XOR_EAX_EAX_33 = b"\x33\xc0"        # xor eax, eax (alternate encoding)
X64_MOV_AL_1 = b"\xb0\x01"              # mov al, 1    (allowJSON = true)
X64_MOV_EAX_0 = b"\xb8\x00\x00\x00\x00" # mov eax, 0   (allowJSON = false)
X64_MOV_EAX_1 = b"\xb8\x01\x00\x00\x00" # mov eax, 1   (allowJSON = true)

# Exact x86_64 NOP encodings safe to skip when scanning immediately before CALL
X64_SAFE_NOPS = (
    b"\x66\x0f\x1f\x84\x00\x00\x00\x00\x00",
    b"\x0f\x1f\x84\x00\x00\x00\x00\x00",
    b"\x0f\x1f\x80\x00\x00\x00\x00",
    b"\x66\x0f\x1f\x44\x00\x00",
    b"\x0f\x1f\x44\x00\x00",
    b"\x0f\x1f\x40\x00",
    b"\x0f\x1f\x00",
    b"\x66\x90",
    b"\x90",
)

# Compatible UserSettings permissionPreset values for eager command execution
EAGER_COMPATIBLE_PRESETS = {
    "AGENT_PERMISSION_PRESET_TURBO",
    "AGENT_PERMISSION_PRESET_AUTO",
    "AGENT_PERMISSION_PRESET_NONE",
    "TURBO",
    "AUTO",
    "NONE",
}


def sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as f:
        for chunk in iter(lambda: f.read(1024 * 1024), b""):
            h.update(chunk)
    return h.hexdigest()


def _stale_dir() -> Path:
    return BACKUP_DIR / "stale"


def _win_retry(fn, delays: Tuple[float, ...] = (0.05, 0.1, 0.2, 0.4)):
    """Retry transient Windows AV/indexer file locks (WinError 5/32)."""
    for i, delay in enumerate(delays):
        try:
            return fn()
        except OSError as exc:
            if platform.system() != "Windows" or getattr(exc, "winerror", None) not in (5, 32):
                raise
            if i == len(delays) - 1:
                raise
            time.sleep(delay)


def atomic_write_bytes(dest: Path, content: bytes, mode: Optional[int] = None) -> None:
    """Atomically write bytes to dest via sibling temporary file and os.replace."""
    dest.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_str = tempfile.mkstemp(prefix=f".{dest.name}.tmp.", dir=str(dest.parent))
    tmp_path = Path(tmp_str)
    try:
        with os.fdopen(fd, "wb") as f:
            f.write(content)
            f.flush()
            os.fsync(f.fileno())
        if mode is not None:
            os.chmod(tmp_path, mode)
        _win_retry(lambda: os.replace(tmp_path, dest))
    except Exception:
        tmp_path.unlink(missing_ok=True)
        raise


def is_native_binary(path: Path) -> bool:
    """Return True if path begins with a Mach-O 64-bit, ELF, or PE/MZ magic header."""
    try:
        with path.open("rb") as f:
            head = f.read(4)
        return head in (b"\xcf\xfa\xed\xfe", b"\x7fELF") or head[:2] == b"MZ"
    except OSError:
        return False


def cleanup_stale_files(extra_dirs: Optional[list[Path]] = None) -> None:
    """Best-effort cleanup of previously swapped-out running Windows binaries."""
    if platform.system() != "Windows":
        return
    stale_dir = _stale_dir()
    dirs = [stale_dir]
    if extra_dirs:
        dirs.extend(extra_dirs)
    for d in dirs:
        if not d.exists():
            continue
        patterns = ["*.old"] if d == stale_dir else [".*.pure.stale.*.old"]
        for pat in patterns:
            for item in d.glob(pat):
                try:
                    item.unlink()
                except OSError:
                    pass
    try:
        if stale_dir.exists() and not any(stale_dir.iterdir()):
            stale_dir.rmdir()
    except OSError:
        pass


def atomic_replace_binary(tmp_path: Path, target: Path) -> bool:
    """
    Replace `target` with `tmp_path`.
    Returns True if a Windows running-binary hot-swap was used (requires app restart to unload old image).
    """
    for attempt in range(2):
        try:
            os.replace(tmp_path, target)
            return False
        except OSError as exc:
            if platform.system() != "Windows":
                raise
            if getattr(exc, "winerror", None) not in (5, 32):
                raise
            if attempt == 0:
                time.sleep(0.05)

    # Windows locks running .exe files against overwrite/delete, but allows same-volume rename.
    ts_ns = time.time_ns()
    pid = os.getpid()
    stale_dir = _stale_dir()
    sibling_stale = target.parent / f".{target.name}.pure.stale.{pid}.{ts_ns}.old"
    stale_path = sibling_stale

    same_drive = bool(target.drive and stale_dir.drive and target.drive.lower() == stale_dir.drive.lower())
    moved = False
    if same_drive:
        try:
            stale_dir.mkdir(parents=True, exist_ok=True)
            cand = stale_dir / f"{target.name}.{pid}.{ts_ns}.old"
            os.rename(target, cand)
            stale_path = cand
            moved = True
        except OSError:
            moved = False
    if not moved:
        os.rename(target, stale_path)

    try:
        _win_retry(lambda: os.replace(tmp_path, target))
    except Exception:
        try:
            os.rename(stale_path, target)
        except OSError:
            pass
        raise
    return True


def atomic_copy_file(src: Path, dest: Path) -> bool:
    """Atomically copy src to dest via sibling temporary file and os.replace (with Windows hot-swap)."""
    dest.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_str = tempfile.mkstemp(prefix=f".{dest.name}.tmp.", dir=str(dest.parent))
    tmp_path = Path(tmp_str)
    try:
        os.close(fd)
        shutil.copy2(src, tmp_path)
        return atomic_replace_binary(tmp_path, dest)
    except Exception:
        tmp_path.unlink(missing_ok=True)
        raise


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
    elif system == "Windows":
        local_app = os.environ.get("LOCALAPPDATA", "")
        prog_files = os.environ.get("ProgramFiles", "")
        if local_app:
            candidates.extend([
                Path(local_app) / "Programs" / "antigravity" / "resources" / "bin" / "language_server.exe",
                Path(local_app) / "Programs" / "Antigravity" / "resources" / "bin" / "language_server.exe",
                Path(local_app) / "Antigravity" / "resources" / "bin" / "language_server.exe",
                Path(local_app) / "Programs" / "agy" / "agy.exe",
            ])
        if prog_files:
            candidates.extend([
                Path(prog_files) / "Antigravity" / "resources" / "bin" / "language_server.exe",
            ])
        candidates.append(Path.home() / ".local" / "bin" / "agy.exe")

    # CLI (`agy`)
    for cmd_name in ("agy.exe", "agy") if system == "Windows" else ("agy",):
        agy_which = shutil.which(cmd_name)
        if agy_which:
            candidates.append(Path(agy_which))

    if system != "Windows":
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
            if rp.is_file() and rp not in seen and (system != "Windows" or is_native_binary(rp)):
                seen.add(rp)
                found.append(rp)
        except OSError:
            continue
    return found


def parse_binary_sections(data: bytes) -> Tuple[str, str, dict[str, Tuple[int, int, int]]]:
    """Return (fmt, arch, sections_map[name] = (va, size, file_offset))."""
    if len(data) < 32:
        raise RuntimeError("Binary file is too small to parse headers")

    magic4 = struct.unpack_from("<I", data, 0)[0]

    # Mach-O 64-bit little-endian
    if magic4 == 0xFEEDFACF:
        _, cputype, _, _, ncmds, sizeofcmds, _, _ = struct.unpack_from("<IIIIIIII", data, 0)
        if cputype == 0x0100000C:
            arch = "arm64"
        elif cputype == 0x01000007:
            arch = "x86_64"
        else:
            raise RuntimeError(f"Unsupported Mach-O cputype: {hex(cputype)}")

        cmds_end = 32 + sizeofcmds
        if cmds_end > len(data):
            raise RuntimeError(
                f"Malformed Mach-O header: load commands exceed file size ({cmds_end} > {len(data)})"
            )

        sections: dict[str, Tuple[int, int, int]] = {}
        off = 32
        for _ in range(ncmds):
            if off + 8 > cmds_end or off + 8 > len(data):
                raise RuntimeError("Truncated Mach-O load command header")
            cmd, cmdsize = struct.unpack_from("<II", data, off)
            if cmdsize < 8:
                raise RuntimeError(f"Invalid Mach-O load command size: {cmdsize}")
            if off + cmdsize > cmds_end or off + cmdsize > len(data):
                raise RuntimeError(f"Mach-O load command exceeds bounds (off={off}, cmdsize={cmdsize})")

            if cmd == 0x19:  # LC_SEGMENT_64
                if cmdsize < 72:
                    raise RuntimeError(f"Truncated LC_SEGMENT_64 command (cmdsize={cmdsize})")
                nsects = struct.unpack_from("<I", data, off + 64)[0]
                if 72 + nsects * 80 > cmdsize:
                    raise RuntimeError("Mach-O section headers exceed LC_SEGMENT_64 cmdsize")
                sect_off = off + 72
                for _ in range(nsects):
                    sname, sgname, addr, size, foff = struct.unpack_from("<16s16sQQI", data, sect_off)
                    sname_str = sname.split(b"\x00", 1)[0].decode("ascii", errors="ignore")
                    sgname_str = sgname.split(b"\x00", 1)[0].decode("ascii", errors="ignore")
                    entry = (addr, size, foff)
                    if sgname_str:
                        sections[f"{sgname_str}.{sname_str}"] = entry
                    # Preserve __TEXT section over later duplicate section names (e.g. __DATA_CONST.__rodata)
                    if sname_str not in sections or sgname_str == "__TEXT":
                        sections[sname_str] = entry
                    sect_off += 80
            off += cmdsize
        return "macho", arch, sections

    # ELF 64-bit little-endian
    if len(data) >= 64 and data[:4] == b"\x7fELF" and data[4] == 2 and data[5] == 1:
        e_machine = struct.unpack_from("<H", data, 18)[0]
        if e_machine == 0xB7:
            arch = "arm64"
        elif e_machine == 0x3E:
            arch = "x86_64"
        else:
            raise RuntimeError(f"Unsupported ELF e_machine: {hex(e_machine)}")

        e_shoff = struct.unpack_from("<Q", data, 40)[0]
        e_shentsize, e_shnum, e_shstrndx = struct.unpack_from("<HHH", data, 58)
        if e_shoff == 0 or e_shnum == 0 or e_shentsize < 64:
            raise RuntimeError("Malformed ELF section header table")
        if e_shoff + e_shnum * e_shentsize > len(data):
            raise RuntimeError("ELF section header table exceeds file size")
        if e_shstrndx >= e_shnum:
            raise RuntimeError(f"Invalid ELF e_shstrndx ({e_shstrndx} >= {e_shnum})")

        shstr_hdr = e_shoff + e_shstrndx * e_shentsize
        shstr_off = struct.unpack_from("<Q", data, shstr_hdr + 24)[0]
        shstr_sz = struct.unpack_from("<Q", data, shstr_hdr + 32)[0]
        if shstr_off + shstr_sz > len(data):
            raise RuntimeError("ELF .shstrtab exceeds file size")
        shstr = data[shstr_off:shstr_off + shstr_sz]

        sections = {}
        for i in range(e_shnum):
            sh = e_shoff + i * e_shentsize
            sh_name, _, _, sh_addr, sh_offset, sh_size = struct.unpack_from("<IIQQQQ", data, sh)
            if sh_name >= len(shstr):
                continue
            end = shstr.find(b"\x00", sh_name)
            if end == -1:
                end = len(shstr)
            name = shstr[sh_name:end].decode("ascii", errors="ignore")
            sections[name] = (sh_addr, sh_size, sh_offset)
        return "elf", arch, sections

    # Windows PE32+ (64-bit)
    if data[:2] == b"MZ" and len(data) > 0x40:
        pe_off = struct.unpack_from("<I", data, 0x3C)[0]
        if pe_off + 24 <= len(data) and data[pe_off:pe_off + 4] == b"PE\x00\x00":
            machine, num_sections, _, sym_off, num_syms, opt_hdr_size, _ = struct.unpack_from(
                "<HHIIIHH", data, pe_off + 4
            )
            if machine == 0x8664:
                arch = "x86_64"
            elif machine == 0xAA64:
                arch = "arm64"
            else:
                raise RuntimeError(f"Unsupported PE machine: {hex(machine)}")

            opt_off = pe_off + 24
            if opt_hdr_size < 32 or opt_off + 32 > len(data) or opt_off + opt_hdr_size > len(data):
                raise RuntimeError("Truncated PE optional header")
            opt_magic = struct.unpack_from("<H", data, opt_off)[0]
            if opt_magic != 0x20B:
                raise RuntimeError(f"Unsupported PE optional header magic: {hex(opt_magic)} (expected PE32+ / 0x20b)")
            image_base = struct.unpack_from("<Q", data, opt_off + 24)[0]

            sect_off = opt_off + opt_hdr_size
            if sect_off + num_sections * 40 > len(data):
                raise RuntimeError("PE section header table exceeds file size")

            strtab_off = sym_off + num_syms * 18 if sym_off and num_syms else 0
            sections = {}
            for i in range(num_sections):
                s = sect_off + i * 40
                raw_name, _vsize, rva, raw_size, raw_ptr = struct.unpack_from("<8sIIII", data, s)
                name = raw_name.rstrip(b"\x00").decode("ascii", errors="ignore")
                if name.startswith("/") and strtab_off and strtab_off < len(data):
                    try:
                        so = int(name[1:])
                        if strtab_off + so < len(data):
                            end = data.find(b"\x00", strtab_off + so)
                            if end == -1:
                                end = len(data)
                            name = data[strtab_off + so:end].decode("ascii", errors="ignore")
                    except ValueError:
                        pass
                sections[name] = (image_base + rva, raw_size, raw_ptr)
            return "pe", arch, sections

    raise RuntimeError("Unsupported binary format (expected 64-bit Mach-O, ELF, or PE32+)")


def locate_gopclntab(
    data: bytes,
    arch: str,
    sections: dict[str, Tuple[int, int, int]],
) -> bytes:
    """Return a slice starting at the Go 1.20+ gopclntab header (dedicated section or embedded in .rdata)."""
    pcln_keys = [k for k in sections if "gopcln" in k]
    if pcln_keys:
        _, pc_size, pc_foff = sections[pcln_keys[0]]
        if pc_size < 72 or pc_foff + pc_size > len(data):
            raise RuntimeError("gopclntab section is truncated or out of bounds")
        return data[pc_foff:pc_foff + pc_size]

    # On Windows PE binaries, Go embeds gopclntab inside `.rdata` (no dedicated section).
    search_regions: list[Tuple[int, int]] = []
    for key in (".rdata", ".rodata", ".data"):
        if key in sections:
            _, sz, foff = sections[key]
            if sz >= 72 and foff + sz <= len(data):
                search_regions.append((foff, foff + sz))

    min_lc = 4 if arch == "arm64" else 1
    header_sig = struct.pack("<I", 0xFFFFFFF1) + bytes((0, 0, min_lc, 8))

    for reg_start, reg_end in search_regions:
        pos = reg_start
        while True:
            idx = data.find(header_sig, pos, reg_end)
            if idx == -1:
                break
            if idx + 72 <= reg_end:
                nfunc, _, _, funcname_off, _, _, _, pcln_off = struct.unpack_from("<QQQQQQQQ", data, idx + 8)
                rem = reg_end - idx
                if 0 < nfunc < 5_000_000 and 0 < funcname_off < rem and 0 < pcln_off < rem:
                    if pcln_off + nfunc * 8 <= rem:
                        return data[idx:reg_end]
            pos = idx + 1

    raise RuntimeError("Could not find gopclntab section")


def _arm64_is_branch(insn: int) -> bool:
    """Return True if an A64 instruction is a branch, call, return, or exception trap."""
    if (insn & 0x7C000000) == 0x14000000:  # B / BL
        return True
    if (insn & 0xFF000010) == 0x54000000:  # B.cond
        return True
    if (insn & 0x7C000000) == 0x34000000:  # CBZ / CBNZ / TBZ / TBNZ
        return True
    if (insn & 0xFE000000) == 0xD6000000:  # BR / BLR / RET / ERET / DRPS
        return True
    if (insn & 0xFF000000) == 0xD4000000:  # SVC / HVC / SMC / BRK / HLT
        return True
    return False


def _arm64_writes_x0(insn: int) -> bool:
    """Return True if an A64 instruction writes to GP register X0/W0."""
    rd = insn & 0x1F
    op0 = (insn >> 25) & 0xF

    # Data processing — immediate (100x) or register (x101)
    if op0 in (0x8, 0x9, 0x5, 0xD):
        return rd == 0

    # System instructions: MRS Xt, <sysreg>
    if (insn & 0xFFF00000) == 0xD5300000:
        return rd == 0

    # Loads & Stores (x1x0): check GP loads & writeback addressing
    if (op0 & 0x5) == 0x4:
        is_simd_fp = ((insn >> 26) & 1) == 1
        rn = (insn >> 5) & 0x1F

        # Load register (literal): LDR Wt/Xt/SWt
        if (insn & 0x3B000000) == 0x18000000:
            opc = (insn >> 30) & 0x3
            return (not is_simd_fp) and opc != 3 and rd == 0

        # Load/Store Pair (LDP/STP)
        if (insn & 0x3A000000) == 0x28000000:
            is_load = ((insn >> 22) & 1) == 1
            mode = (insn >> 23) & 0x3
            rt2 = (insn >> 10) & 0x1F
            if mode in (1, 3) and rn == 0:  # post/pre-index writeback to Rn
                return True
            if is_load and not is_simd_fp and (rd == 0 or rt2 == 0):
                return True
            return False

        # Load/Store Single Register (unsigned offset, unscaled, reg-offset, pre/post-index)
        if (insn & 0x3A000000) == 0x38000000:
            opc = (insn >> 22) & 0x3
            size = (insn >> 30) & 0x3
            # Check pre/post-index writeback (bit 24 == 0, bit 21 == 0, bits 11:10 in {1, 3})
            if ((insn >> 24) & 1) == 0 and ((insn >> 21) & 1) == 0 and ((insn >> 10) & 0x3) in (1, 3):
                if rn == 0:
                    return True
            if not is_simd_fp:
                # opc == 0 is store; size == 3 & opc == 2 is PRFM
                is_load = opc != 0 and not (size == 3 and opc == 2)
                if is_load and rd == 0:
                    return True
            return False

        # Exclusive / ordered loads (LDXR/LDAXR/LDAR/CAS/LDADD etc.)
        if (insn & 0x3F000000) == 0x08000000:
            is_load = ((insn >> 22) & 1) == 1
            if is_load and rd == 0:
                return True
            return False

    # Scalar FP/SIMD to GP transfers (FMOV Xd/Wd, ..., FCVT* Xd/Wd, ...)
    if (insn & 0x5F200000) == 0x1E200000 and ((insn >> 16) & 0x7) in (0, 2, 4, 6):
        return rd == 0

    return False


def _find_x64_arg_site(chunk: bytes, call_off: int, init_foff: int, init_va: int) -> Optional[dict]:
    """Safely scan immediately before an x86_64 CALL rel32 for zero/one arg setup."""
    end = call_off
    for _ in range(4):  # Direct match first, then up to 3 exact NOP paddings
        if end >= 5:
            b5 = chunk[end - 5:end]
            if b5 == X64_MOV_EAX_0:
                return {
                    "offset": init_foff + end - 5,
                    "va": init_va + end - 5,
                    "state": "unpatched",
                    "current_bytes": b5,
                    "patched_bytes": X64_MOV_EAX_1,
                }
            if b5 == X64_MOV_EAX_1:
                return {
                    "offset": init_foff + end - 5,
                    "va": init_va + end - 5,
                    "state": "patched",
                    "current_bytes": b5,
                    "patched_bytes": X64_MOV_EAX_1,
                }
        if end >= 2:
            b2 = chunk[end - 2:end]
            if b2 in (X64_XOR_EAX_EAX_31, X64_XOR_EAX_EAX_33):
                return {
                    "offset": init_foff + end - 2,
                    "va": init_va + end - 2,
                    "state": "unpatched",
                    "current_bytes": b2,
                    "patched_bytes": X64_MOV_AL_1,
                }
            if b2 == X64_MOV_AL_1:
                return {
                    "offset": init_foff + end - 2,
                    "va": init_va + end - 2,
                    "state": "patched",
                    "current_bytes": b2,
                    "patched_bytes": X64_MOV_AL_1,
                }

        # Step back only across exact known NOP encodings
        stepped = False
        for nop in X64_SAFE_NOPS:
            nlen = len(nop)
            if end >= nlen and chunk[end - nlen:end] == nop:
                end -= nlen
                stepped = True
                break
        if not stepped:
            break
    return None


def _find_patch_site_parsed(
    data: bytes,
    fmt: str,
    arch: str,
    sections: dict[str, Tuple[int, int, int]],
) -> dict:
    """Locate the allowJSON instruction before `newAgentsCustomization` in `customizations.init`."""
    text_key = "__TEXT.__text" if "__TEXT.__text" in sections else ("__text" if "__text" in sections else ".text")
    if text_key not in sections:
        raise RuntimeError("Could not find text section")
    text_addr, text_size, text_foff = sections[text_key]
    if text_size == 0 or text_foff + text_size > len(data):
        raise RuntimeError("Text section bounds exceed binary size")

    pc = locate_gopclntab(data, arch, sections)

    magic = struct.unpack_from("<I", pc, 0)[0]
    if magic != 0xFFFFFFF1:
        raise RuntimeError(f"Unsupported Go pclntab magic: {hex(magic)} (expected 0xfffffff1 / Go 1.20+)")

    (
        nfunc,
        nfiles,
        text_start,
        funcname_off,
        cu_off,
        filetab_off,
        pctab_off,
        pcln_off,
    ) = struct.unpack_from("<QQQQQQQQ", pc, 8)
    _ = (nfiles, cu_off, filetab_off, pctab_off)

    if nfunc == 0:
        raise RuntimeError("Empty gopclntab (nfunc == 0)")
    if pcln_off + nfunc * 8 > len(pc):
        raise RuntimeError("gopclntab functab exceeds section size")
    if funcname_off >= len(pc):
        raise RuntimeError("gopclntab funcname table offset out of bounds")

    first_entryoff = struct.unpack_from("<I", pc, pcln_off)[0]
    # In Go 1.20+, functab entryoff is relative to pcHeader.textStart when textStart != 0
    # (critical on externally-linked Linux ELF where crt1.o precedes Go's runtime.text).
    # On PIE binaries (e.g. macOS Mach-O) where textStart == 0 before load-time relocation,
    # fall back to text_addr - first_entryoff.
    base = text_start if text_start != 0 else (text_addr - first_entryoff)

    target_va: Optional[int] = None
    init_va: Optional[int] = None
    init_end_va: Optional[int] = None

    for i in range(nfunc):
        entryoff, funcoff = struct.unpack_from("<II", pc, pcln_off + i * 8)
        func_pos = pcln_off + funcoff
        if func_pos + 8 > len(pc):
            raise RuntimeError(f"gopclntab _func entry {i} out of bounds")
        _, nameoff = struct.unpack_from("<Ii", pc, func_pos)
        name_start = funcname_off + nameoff
        if name_start < 0 or name_start >= len(pc):
            continue
        end = pc.find(b"\x00", name_start)
        if end == -1:
            end = len(pc)
        name = pc[name_start:end].decode("utf-8", errors="replace")
        if name.endswith("customizations/customizations.newAgentsCustomization"):
            target_va = base + entryoff
        elif name.endswith("customizations/customizations.init"):
            init_va = base + entryoff
            if i + 1 < nfunc:
                next_entry = struct.unpack_from("<I", pc, pcln_off + (i + 1) * 8)[0]
                init_end_va = base + next_entry
            elif pcln_off + (i + 1) * 8 + 4 <= len(pc):
                sentinel_entry = struct.unpack_from("<I", pc, pcln_off + (i + 1) * 8)[0]
                init_end_va = base + sentinel_entry if sentinel_entry > entryoff else min(
                    init_va + 0x2000, text_addr + text_size
                )
            else:
                init_end_va = min(init_va + 0x2000, text_addr + text_size)

    if target_va is None or init_va is None or init_end_va is None:
        raise RuntimeError("Could not locate customizations.init or customizations.newAgentsCustomization")

    if init_va < text_addr or init_va >= text_addr + text_size:
        raise RuntimeError(
            f"customizations.init VA {hex(init_va)} outside text section "
            f"[{hex(text_addr)}, {hex(text_addr + text_size)})"
        )
    init_end_va = min(init_end_va, text_addr + text_size)
    if init_end_va <= init_va:
        raise RuntimeError(f"Invalid customizations.init bounds: [{hex(init_va)}, {hex(init_end_va)})")

    init_foff = text_foff + (init_va - text_addr)
    init_len = min(init_end_va - init_va, MAX_INIT_SCAN_LEN)
    if init_foff < 0 or init_foff + init_len > len(data):
        raise RuntimeError("customizations.init file slice out of bounds")

    if arch == "arm64":
        call_offsets: list[int] = []
        for d in range(0, init_len - 3, 4):
            insn = struct.unpack_from("<I", data, init_foff + d)[0]
            if (insn & 0xFC000000) == 0x94000000:  # BL imm26
                imm26 = insn & 0x03FFFFFF
                if imm26 & 0x02000000:
                    imm26 -= 0x04000000
                pc_va = init_va + d
                if pc_va + (imm26 << 2) == target_va:
                    call_offsets.append(d)

        if len(call_offsets) == 0:
            raise RuntimeError("BL customizations.newAgentsCustomization not found inside customizations.init")
        if len(call_offsets) > 1:
            raise RuntimeError(
                f"Expected exactly 1 BL customizations.newAgentsCustomization inside customizations.init, "
                f"found {len(call_offsets)} (refusing ambiguous patch)"
            )

        call_d = call_offsets[0]
        inspected: list[str] = []
        for back in (4, 8, 12):
            if call_d < back:
                break
            patch_foff = init_foff + call_d - back
            cur_insn = struct.unpack_from("<I", data, patch_foff)[0]
            inspected.append(f"0x{cur_insn:08x}")
            if cur_insn in ARM64_UNPATCHED_TO_PATCHED:
                patched_insn = ARM64_UNPATCHED_TO_PATCHED[cur_insn]
                return {
                    "fmt": fmt,
                    "arch": arch,
                    "offset": patch_foff,
                    "va": init_va + call_d - back,
                    "state": "unpatched",
                    "current_bytes": struct.pack("<I", cur_insn),
                    "patched_bytes": struct.pack("<I", patched_insn),
                }
            if cur_insn in ARM64_PATCHED_INSNS:
                return {
                    "fmt": fmt,
                    "arch": arch,
                    "offset": patch_foff,
                    "va": init_va + call_d - back,
                    "state": "patched",
                    "current_bytes": struct.pack("<I", cur_insn),
                    "patched_bytes": struct.pack("<I", cur_insn),
                }
            if _arm64_is_branch(cur_insn) or _arm64_writes_x0(cur_insn):
                break

        raise RuntimeError(
            f"Unexpected ARM64 instruction(s) before BL newAgentsCustomization: {', '.join(inspected) or 'none'}"
        )

    if arch == "x86_64":
        chunk = data[init_foff:init_foff + init_len]
        call_offsets = []
        for d in range(0, len(chunk) - 4):
            if chunk[d] == 0xE8:  # CALL rel32
                rel32 = struct.unpack_from("<i", chunk, d + 1)[0]
                pc_va = init_va + d
                if pc_va + 5 + rel32 == target_va:
                    call_offsets.append(d)

        if len(call_offsets) == 0:
            raise RuntimeError("CALL customizations.newAgentsCustomization not found inside customizations.init")
        if len(call_offsets) > 1:
            raise RuntimeError(
                f"Expected exactly 1 CALL customizations.newAgentsCustomization inside customizations.init, "
                f"found {len(call_offsets)} (refusing ambiguous patch)"
            )

        call_d = call_offsets[0]
        match = _find_x64_arg_site(chunk, call_d, init_foff, init_va)
        if match is not None:
            match["fmt"] = fmt
            match["arch"] = arch
            return match

        window = chunk[max(0, call_d - 5):call_d]
        raise RuntimeError(
            f"Unexpected x86_64 bytes before CALL newAgentsCustomization: {window.hex()}"
        )

    raise RuntimeError(f"Unsupported arch: {arch}")


def find_patch_site(data: bytes) -> dict:
    """Locate the allowJSON=false instruction before `newAgentsCustomization` in `customizations.init`."""
    fmt, arch, sections = parse_binary_sections(data)
    return _find_patch_site_parsed(data, fmt, arch, sections)


def backup_key_for(target: Path) -> str:
    h = hashlib.sha256(str(target).encode("utf-8")).hexdigest()[:10]
    return f"{target.name}-{h}"


def is_corrupted_identifier(identifier: Optional[str]) -> bool:
    return bool(identifier) and identifier.startswith(".")


def extract_codesign_identifier(path: Path) -> Optional[str]:
    """Extract `Identifier=` from `codesign -dv <path>` (stderr)."""
    res = subprocess.run(
        ["codesign", "-dv", str(path)],
        capture_output=True,
        check=False,
    )
    if res.returncode != 0:
        return None
    text = res.stderr.decode("utf-8", errors="replace") + "\n" + res.stdout.decode("utf-8", errors="replace")
    for line in text.splitlines():
        if line.startswith("Identifier="):
            ident = line.split("=", 1)[1].strip()
            return ident or None
    return None


def extract_codesign_entitlements(path: Path) -> Optional[bytes]:
    """Extract XML entitlements via `--entitlements - --xml`, falling back to deprecated `:-`."""
    res = subprocess.run(
        ["codesign", "-d", "--entitlements", "-", "--xml", str(path)],
        capture_output=True,
        check=False,
    )
    if res.returncode != 0:
        res = subprocess.run(
            ["codesign", "-d", "--entitlements", ":-", str(path)],
            capture_output=True,
            check=False,
        )
    if res.returncode == 0 and res.stdout.strip().startswith(b"<?xml"):
        return res.stdout
    return None


def resolve_codesign_identifier(
    target: Path,
    backup_bin: Optional[Path] = None,
    meta_identifier: Optional[str] = None,
) -> str:
    """Resolve the true macOS codesign Identifier, recovering from `.`-corrupted values if needed."""
    cur_ident = extract_codesign_identifier(target)
    if cur_ident and not is_corrupted_identifier(cur_ident):
        return cur_ident

    if meta_identifier and not is_corrupted_identifier(meta_identifier):
        return meta_identifier

    if backup_bin is not None and backup_bin.exists():
        backup_ident = extract_codesign_identifier(backup_bin)
        if backup_ident and not is_corrupted_identifier(backup_ident):
            return backup_ident

    # Official `agy` CLI uses Identifier=cli; other binaries default to basename
    if target.name == "agy":
        return "cli"
    return target.name


def codesign_macho(
    original_path: Path,
    temp_path: Path,
    identifier: Optional[str] = None,
    backup_bin: Optional[Path] = None,
    meta_identifier: Optional[str] = None,
) -> str:
    """Ad-hoc sign Mach-O binary preserving original Identifier and entitlements."""
    ent_path: Optional[Path] = None
    try:
        ident = (
            identifier
            if (identifier and not is_corrupted_identifier(identifier))
            else resolve_codesign_identifier(original_path, backup_bin=backup_bin, meta_identifier=meta_identifier)
        )

        ent_xml = extract_codesign_entitlements(original_path)
        if ent_xml is None and backup_bin is not None and backup_bin.exists():
            ent_xml = extract_codesign_entitlements(backup_bin)

        if ent_xml is not None:
            fd, ent_str = tempfile.mkstemp(prefix="pure-ent-", suffix=".plist")
            with os.fdopen(fd, "wb") as ef:
                ef.write(ent_xml)
            ent_path = Path(ent_str)

        cmd = ["codesign", "--force", "--sign", "-", "-i", ident]
        if ent_path is not None:
            cmd.extend(["--entitlements", str(ent_path)])
        cmd.append(str(temp_path))
        subprocess.run(cmd, check=True, capture_output=True)
        subprocess.run(["codesign", "--verify", str(temp_path)], check=True, capture_output=True)
        return ident
    finally:
        if ent_path is not None and ent_path.exists():
            ent_path.unlink(missing_ok=True)


def _load_meta_safe(meta_path: Path) -> Optional[dict[str, Any]]:
    if not meta_path.exists():
        return None
    try:
        loaded = json.loads(meta_path.read_text(encoding="utf-8"))
        return loaded if isinstance(loaded, dict) else None
    except (OSError, json.JSONDecodeError):
        return None


def patch_binary(target: Path) -> str:
    cleanup_stale_files([target.parent])
    data = target.read_bytes()
    info = find_patch_site(data)
    key = backup_key_for(target)
    backup_bin = BACKUP_DIR / f"{key}.orig"
    backup_meta = BACKUP_DIR / f"{key}.meta.json"
    is_macos_macho = info["fmt"] == "macho" and platform.system() == "Darwin"

    if info["state"] == "patched":
        if is_macos_macho:
            cur_ident = extract_codesign_identifier(target)
            if is_corrupted_identifier(cur_ident):
                existing_meta = _load_meta_safe(backup_meta)
                meta_ident = existing_meta.get("orig_identifier") if existing_meta else None
                true_ident = resolve_codesign_identifier(
                    target,
                    backup_bin=backup_bin if backup_bin.exists() else None,
                    meta_identifier=meta_ident if isinstance(meta_ident, str) else None,
                )
                fd, tmp_str = tempfile.mkstemp(prefix=f".{target.name}.pure.", dir=str(target.parent))
                tmp_path = Path(tmp_str)
                try:
                    os.close(fd)
                    st = target.stat()
                    shutil.copy2(target, tmp_path)
                    os.chmod(tmp_path, stat.S_IMODE(st.st_mode))
                    signed_ident = codesign_macho(
                        target,
                        tmp_path,
                        identifier=true_ident,
                        backup_bin=backup_bin if backup_bin.exists() else None,
                        meta_identifier=meta_ident if isinstance(meta_ident, str) else None,
                    )
                    new_patched_sha = sha256_file(tmp_path)
                    os.replace(tmp_path, target)
                except Exception:
                    tmp_path.unlink(missing_ok=True)
                    raise

                if existing_meta is not None:
                    # Keep orig_sha256 strictly immutable; update patched_sha256 & orig_identifier atomically
                    existing_meta["patched_sha256"] = new_patched_sha
                    existing_meta["orig_identifier"] = signed_ident
                    existing_meta["repaired_at"] = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())
                    atomic_write_bytes(
                        backup_meta,
                        (json.dumps(existing_meta, indent=2) + "\n").encode("utf-8"),
                    )

                print(f"[OK] Repaired codesign Identifier for {target}: {cur_ident} -> {signed_ident}")
                return "repaired"

        print(f"[OK] Already patched: {target} ({info['arch']} @0x{info['offset']:x})")
        return "already_patched"

    orig_sha = hashlib.sha256(data).hexdigest()
    orig_identifier: Optional[str] = None
    if is_macos_macho:
        orig_identifier = resolve_codesign_identifier(
            target,
            backup_bin=backup_bin if backup_bin.exists() else None,
        )

    # Step 1: Build and codesign patched temp file BEFORE modifying any backup or target
    fd, tmp_str = tempfile.mkstemp(prefix=f".{target.name}.pure.", dir=str(target.parent))
    tmp_path = Path(tmp_str)
    hot_swapped = False
    try:
        os.close(fd)
        st = target.stat()
        patched = bytearray(data)
        off = info["offset"]
        new_bytes = info["patched_bytes"]
        patched[off:off + len(new_bytes)] = new_bytes
        tmp_path.write_bytes(patched)
        if platform.system() != "Windows":
            os.chmod(tmp_path, stat.S_IMODE(st.st_mode))

        if is_macos_macho:
            orig_identifier = codesign_macho(
                target,
                tmp_path,
                identifier=orig_identifier,
                backup_bin=backup_bin if backup_bin.exists() else None,
            )

        patched_sha = sha256_file(tmp_path)

        # Step 2: Atomically write/verify .orig backup only after patched temp succeeded
        BACKUP_DIR.mkdir(parents=True, exist_ok=True)
        if not (backup_bin.exists() and sha256_file(backup_bin) == orig_sha):
            atomic_copy_file(target, backup_bin)

        # Step 3: Atomically swap patched binary into place
        hot_swapped = atomic_replace_binary(tmp_path, target)
    except Exception:
        tmp_path.unlink(missing_ok=True)
        raise

    # Step 4: Atomically write metadata with immutable orig_sha256 separate from patched_sha256
    meta: dict[str, Any] = {
        "path": str(target),
        "arch": info["arch"],
        "fmt": info["fmt"],
        "offset": info["offset"],
        "orig_sha256": orig_sha,
        "patched_sha256": patched_sha,
        "orig_identifier": orig_identifier,
        "orig_bytes_hex": info["current_bytes"].hex(),
        "patched_bytes_hex": new_bytes.hex(),
        "backup_file": str(backup_bin),
        "patched_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
    }
    atomic_write_bytes(backup_meta, (json.dumps(meta, indent=2) + "\n").encode("utf-8"))

    id_msg = f", Identifier={orig_identifier}" if orig_identifier else ""
    print(
        f"[OK] Patched {target} ({info['arch']} @0x{info['offset']:x}: "
        f"{info['current_bytes'].hex()} -> {new_bytes.hex()}{id_msg})"
    )
    if hot_swapped:
        print("     Used Windows running-binary hot-swap (current session stays alive; restart Antigravity to activate).")
    print(f"     Original backup saved -> {backup_bin}")
    return "patched"


def unpatch_all(targets: Optional[list[Path]] = None) -> int:
    """Restore backed-up binaries. Returns 0 iff all matched targets cleanly restored/original, else 1."""
    cleanup_stale_files([t.parent for t in targets] if targets else None)
    wanted: Optional[set[Path]] = {t.resolve() for t in targets} if targets else None
    failures = 0

    metas = sorted(BACKUP_DIR.glob("*.meta.json")) if BACKUP_DIR.exists() else []
    if not metas:
        if wanted:
            for t in sorted(wanted):
                if not t.exists():
                    print(f"[INFO] Target does not exist, skipping: {t}")
                    continue
                try:
                    st = find_patch_site(t.read_bytes())["state"]
                    if st == "patched":
                        print(f"[ERROR] No backup metadata found for patched target: {t}", file=sys.stderr)
                        failures += 1
                    else:
                        print(f"[OK] Already unpatched: {t}")
                except Exception as e:
                    print(f"[ERROR] Failed inspecting {t}: {e}", file=sys.stderr)
                    failures += 1
            return 1 if failures else 0
        print("[INFO] No patch backups found.")
        return 0

    matched_targets: set[Path] = set()
    matched_records = 0

    for meta_path in metas:
        try:
            meta = json.loads(meta_path.read_text(encoding="utf-8"))
            target_str = meta["path"]
            backup_str = meta["backup_file"]
            orig_sha = meta["orig_sha256"]
            patched_sha = meta["patched_sha256"]
        except Exception as e:
            if wanted is None:
                print(f"[ERROR] Corrupt metadata file {meta_path}: {e}", file=sys.stderr)
                failures += 1
            continue

        target = Path(target_str)
        try:
            target_resolved = target.resolve()
        except OSError:
            target_resolved = target
        if wanted is not None and target_resolved not in wanted and target not in wanted:
            continue

        matched_records += 1
        matched_targets.add(target_resolved)
        backup_bin = Path(backup_str)

        if not target.exists():
            print(f"[INFO] Target no longer exists, skipping: {target}")
            continue

        try:
            cur_sha = sha256_file(target)
        except OSError as e:
            print(f"[ERROR] Could not read {target}: {e}", file=sys.stderr)
            failures += 1
            continue

        if cur_sha == orig_sha:
            print(f"[OK] Already original: {target}")
            continue

        if cur_sha != patched_sha:
            # Check if Antigravity auto-updated to a fresh official unpatched binary
            try:
                st = find_patch_site(target.read_bytes())["state"]
                if st == "unpatched":
                    print(f"[INFO] {target} was already updated to a newer unpatched version; leaving untouched.")
                    continue
            except Exception:
                pass
            print(
                f"[ERROR] {target} hash mismatch (expected {patched_sha[:12]}..., got {cur_sha[:12]}...); "
                f"refusing automatic restore for safety.",
                file=sys.stderr,
            )
            failures += 1
            continue

        if not backup_bin.exists():
            print(f"[ERROR] Backup missing for {target}: {backup_bin}", file=sys.stderr)
            failures += 1
            continue

        try:
            backup_sha = sha256_file(backup_bin)
        except OSError as e:
            print(f"[ERROR] Could not read backup {backup_bin}: {e}", file=sys.stderr)
            failures += 1
            continue

        if backup_sha != orig_sha:
            print(f"[ERROR] Backup integrity check failed for {backup_bin}", file=sys.stderr)
            failures += 1
            continue

        try:
            hot_swapped = atomic_copy_file(backup_bin, target)
            print(f"[OK] Restored original binary -> {target}")
            if hot_swapped:
                print("     Used Windows running-binary hot-swap (restart Antigravity to load restored binary).")
        except Exception as e:
            print(f"[ERROR] Failed to restore {target}: {e}", file=sys.stderr)
            failures += 1

    if wanted is not None:
        for t in sorted(wanted):
            if t in matched_targets:
                continue
            if not t.exists():
                print(f"[INFO] Target does not exist, skipping: {t}")
                continue
            try:
                st = find_patch_site(t.read_bytes())["state"]
                if st == "patched":
                    print(f"[ERROR] No backup metadata found for patched target: {t}", file=sys.stderr)
                    failures += 1
                else:
                    print(f"[OK] Already unpatched: {t}")
            except Exception as e:
                print(f"[ERROR] Failed inspecting {t}: {e}", file=sys.stderr)
                failures += 1
    elif matched_records == 0 and failures == 0:
        print("[INFO] No patch metadata found.")

    return 1 if failures else 0


def status_binaries(targets: list[Path]) -> int:
    """Check patch status & macOS codesign Identifier validity. 0=healthy, 2=unpatched/corrupt, 1=error."""
    cleanup_stale_files([t.parent for t in targets])
    if not targets:
        print("[WARN] No Antigravity binaries found.")
        return 1

    has_error = False
    needs_action = False
    for t in targets:
        try:
            info = find_patch_site(t.read_bytes())
        except Exception as e:
            has_error = True
            print(f"[ERROR    ] {t}: {e}")
            continue

        if info["state"] != "patched":
            needs_action = True
            print(f"[UNPATCHED] {t} ({info['arch']} @0x{info['offset']:x})")
            continue

        if info["fmt"] == "macho" and platform.system() == "Darwin":
            ident = extract_codesign_identifier(t)
            if is_corrupted_identifier(ident):
                needs_action = True
                print(
                    f"[CORRUPT  ] {t} ({info['arch']} @0x{info['offset']:x}, "
                    f"corrupted codesign Identifier={ident})"
                )
                continue
            id_note = f", Identifier={ident}" if ident else ""
            print(f"[PATCHED  ] {t} ({info['arch']} @0x{info['offset']:x}{id_note})")
        else:
            print(f"[PATCHED  ] {t} ({info['arch']} @0x{info['offset']:x})")

    if has_error:
        return 1
    return 2 if needs_action else 0


def extract_referenced_prompt_sections(agent_cfg: dict[str, Any]) -> list[str]:
    """Extract ordered, deduplicated section names from removePromptSections / replacePromptSections / anchors."""
    cfg = agent_cfg.get("config")
    if not isinstance(cfg, dict):
        return []

    ps_configs: list[dict[str, Any]] = []
    cascade_ps = (
        cfg.get("cascadeConfig", {})
        .get("plannerConfig", {})
        .get("promptSectionCustomizationConfig")
    )
    if isinstance(cascade_ps, dict):
        ps_configs.append(cascade_ps)
    top_ps = cfg.get("promptSectionCustomization")
    if isinstance(top_ps, dict):
        ps_configs.append(top_ps)

    names: list[str] = []
    seen: set[str] = set()

    def add_name(val: Any) -> None:
        if isinstance(val, str) and val and val not in seen:
            seen.add(val)
            names.append(val)

    for ps in ps_configs:
        for sec in ps.get("removePromptSections") or []:
            add_name(sec)
        for rep in ps.get("replacePromptSections") or []:
            if isinstance(rep, dict):
                add_name(rep.get("title"))
        for add in ps.get("addPromptSections") or []:
            if isinstance(add, dict):
                add_name(add.get("insertAfterSection"))
                add_name(add.get("insertBeforeSection"))

    mixin_cfg = cfg.get("agentConfig", {}).get("mixinConfig")
    if isinstance(mixin_cfg, dict):
        for item in mixin_cfg.get("promptSections") or []:
            if isinstance(item, dict):
                add_name(item.get("builtinName"))

    return names


def check_prompt_section_in_binary(
    data: bytes,
    sections: dict[str, Tuple[int, int, int]],
    section_name: str,
) -> Optional[str]:
    """Verify a prompt section name still exists in a binary's rodata or gopclntab."""
    ro_entry = (
        sections.get("__TEXT.__rodata")
        or sections.get("__rodata")
        or sections.get(".rodata")
        or sections.get(".rdata")
    )
    if ro_entry is not None and ro_entry[1] > 0 and ro_entry[2] + ro_entry[1] <= len(data):
        ro_slice = data[ro_entry[2]:ro_entry[2] + ro_entry[1]]
    else:
        ro_slice = data

    pc_slice = b""
    pcln_keys = [k for k in sections if "gopcln" in k]
    if pcln_keys:
        _, pc_sz, pc_foff = sections[pcln_keys[0]]
        if pc_sz > 0 and pc_foff + pc_sz <= len(data):
            pc_slice = data[pc_foff:pc_foff + pc_sz]
    elif ".rdata" in sections:
        pc_slice = ro_slice

    tmpl_needle = f"system_prompts/{section_name}.tmpl".encode("utf-8")
    if tmpl_needle in ro_slice:
        return "template"

    mixin_needle = f"{section_name}_section".encode("utf-8")
    if pc_slice and mixin_needle in pc_slice:
        return "mixin"

    raw_needle = section_name.encode("utf-8")
    if raw_needle in ro_slice:
        return "rodata"

    return None


def audit_user_settings(
    config_path: Path,
    wants_eager: bool,
) -> list[str]:
    """Read-only audit of ~/.gemini/config/config.json UserSettings conflicts with eager execution."""
    warnings: list[str] = []
    if not config_path.exists():
        print(f"[INFO] UserSettings file not found (using defaults): {config_path}")
        return warnings

    try:
        raw = json.loads(config_path.read_text(encoding="utf-8"))
        if not isinstance(raw, dict):
            raise ValueError("top-level JSON is not an object")
    except Exception as e:
        msg = f"Could not parse {config_path}: {e}"
        print(f"[WARN] {msg}")
        warnings.append(msg)
        return warnings

    us = raw.get("userSettings") if isinstance(raw.get("userSettings"), dict) else raw
    perm_preset = us.get("permissionPreset")
    auto_policy = us.get("autoExecutionPolicy")
    sandbox = us.get("enableTerminalSandbox")
    secure_mode = us.get("secureModeEnabled")

    conflicts: list[str] = []
    if wants_eager:
        if perm_preset is not None and str(perm_preset).upper() not in EAGER_COMPATIBLE_PRESETS:
            conflicts.append(
                f"permissionPreset={perm_preset!r} (recommended: 'AGENT_PERMISSION_PRESET_TURBO' or 'AGENT_PERMISSION_PRESET_AUTO')"
            )
        if auto_policy is not None and "EAGER" not in str(auto_policy).upper():
            conflicts.append(
                f"autoExecutionPolicy={auto_policy!r} (recommended: 'CASCADE_COMMANDS_AUTO_EXECUTION_EAGER')"
            )
        if sandbox is True:
            conflicts.append("enableTerminalSandbox=true (recommended: false)")
        if secure_mode is True:
            conflicts.append("secureModeEnabled=true (recommended: false)")

    if conflicts:
        print(
            f"[WARN] UserSettings in {config_path} will silently overwrite agent.json's "
            f'commandExecutionPolicy="eager" (ApplySettingsToConfig runs after agent.json):'
        )
        for c in conflicts:
            print(f"       - {c}")
            warnings.append(c)
        print("       (Read-only audit: config.json was NOT modified.)")
    else:
        print(
            f"[OK] UserSettings ({config_path}) compatible with commandExecutionPolicy "
            f"(permissionPreset={perm_preset or 'unset'}, "
            f"autoExecutionPolicy={auto_policy or 'unset'}, "
            f"enableTerminalSandbox={sandbox}, secureModeEnabled={secure_mode})"
        )
    return warnings


def _discover_default_agent_jsons() -> list[Tuple[Path, bool]]:
    """
    Discover agent.json files to inspect when --agent-json is omitted.
    Returns list of (path, is_repo_fallback).
    """
    installed_root = AGENT_DIR.parent
    repo_names: list[str] = []
    if REPO_AGENTS_DIR.is_dir():
        for entry in sorted(REPO_AGENTS_DIR.iterdir()):
            if entry.is_dir() and (entry / "agent.json").is_file():
                repo_names.append(entry.name)
    if not repo_names:
        repo_names = ["pure"]

    installed: list[Tuple[Path, bool]] = []
    for name in repo_names:
        cand = installed_root / name / "agent.json"
        if cand.exists():
            installed.append((cand, False))
    if installed:
        return installed

    fallbacks: list[Tuple[Path, bool]] = []
    for name in repo_names:
        cand = REPO_AGENTS_DIR / name / "agent.json"
        if cand.exists():
            fallbacks.append((cand, True))
    if not fallbacks and REPO_AGENT_JSON.exists():
        fallbacks.append((REPO_AGENT_JSON, True))
    return fallbacks


def doctor_check(
    targets: list[Path],
    agent_json: Optional[Path] = None,
    config_path: Optional[Path] = None,
    agent_jsons: Optional[list[Path]] = None,
) -> int:
    """
    Comprehensive read-only health check:
      (a) Binary patch status & macOS codesign Identifier validity
      (b) agent.json validation, surface == AGENT_SURFACE_HUB, legacy agent.md check
      (c) Prompt section drift check against binaries
      (d) ~/.gemini/config/config.json UserSettings conflict audit
    Exit codes: 0=healthy (advisory warnings allowed), 2=unpatched/corrupted/drift, 1=hard error.
    """
    hard_errors = 0
    critical_issues = 0
    parsed_binaries: list[Tuple[Path, bytes, dict[str, Tuple[int, int, int]]]] = []

    print("=== [1/4] Binary Patch & Codesign Check ===")
    if not targets:
        print("[ERROR] No Antigravity binaries found.", file=sys.stderr)
        hard_errors += 1
    else:
        for t in targets:
            try:
                data = t.read_bytes()
                fmt, arch, sections = parse_binary_sections(data)
                info = _find_patch_site_parsed(data, fmt, arch, sections)
                parsed_binaries.append((t, data, sections))
            except Exception as e:
                print(f"[ERROR] {t}: {e}", file=sys.stderr)
                hard_errors += 1
                continue

            if info["state"] != "patched":
                repatch_cmd = r".\install.ps1 -Repatch" if platform.system() == "Windows" else "./install.sh --repatch"
                print(f"[WARN] {t}: UNPATCHED ({arch} @0x{info['offset']:x}) -- run {repatch_cmd}")
                critical_issues += 1
            elif fmt == "macho" and platform.system() == "Darwin":
                ident = extract_codesign_identifier(t)
                if is_corrupted_identifier(ident):
                    print(
                        f"[WARN] {t}: PATCHED but corrupted codesign Identifier={ident} "
                        f"— run ./install.sh --repatch to repair"
                    )
                    critical_issues += 1
                else:
                    id_note = f", Identifier={ident}" if ident else ""
                    print(f"[OK] {t}: PATCHED ({arch} @0x{info['offset']:x}{id_note})")
            else:
                print(f"[OK] {t}: PATCHED ({arch} @0x{info['offset']:x})")

    print("\n=== [2/4] agent.json Validation ===")
    resolved_agent_jsons: list[Path] = []
    explicit_list: list[Path] = []
    if agent_jsons:
        explicit_list.extend(agent_jsons)
    elif agent_json is not None:
        explicit_list.append(agent_json)

    if explicit_list:
        seen_paths: set[Path] = set()
        for candidate in explicit_list:
            if candidate in seen_paths:
                continue
            seen_paths.add(candidate)
            if not candidate.exists():
                print(f"[ERROR] Specified --agent-json not found: {candidate}", file=sys.stderr)
                hard_errors += 1
            else:
                resolved_agent_jsons.append(candidate)
    else:
        discovered = _discover_default_agent_jsons()
        if not discovered:
            print(
                f"[ERROR] No agent.json found under {AGENT_DIR.parent} or {REPO_AGENTS_DIR}",
                file=sys.stderr,
            )
            hard_errors += 1
        else:
            for path_item, is_fallback in discovered:
                if is_fallback:
                    print(f"[INFO] Installed agent.json not found; inspecting repo template: {path_item}")
                resolved_agent_jsons.append(path_item)

    loaded_agents: list[Tuple[Path, dict[str, Any]]] = []
    for resolved_path in resolved_agent_jsons:
        try:
            loaded = json.loads(resolved_path.read_text(encoding="utf-8"))
            if not isinstance(loaded, dict):
                raise ValueError("top-level JSON must be an object")
        except Exception as e:
            print(f"[ERROR] Invalid JSON in {resolved_path}: {e}", file=sys.stderr)
            hard_errors += 1
            continue

        loaded_agents.append((resolved_path, loaded))
        cfg_obj = loaded.get("config", {})
        agent_config = cfg_obj.get("agentConfig") if isinstance(cfg_obj, dict) else None
        mixin_cfg = agent_config.get("mixinConfig") if isinstance(agent_config, dict) else None
        if isinstance(mixin_cfg, dict):
            prompt_secs = mixin_cfg.get("promptSections") or []
            tool_names = {
                t.get("name") for t in (mixin_cfg.get("tools") or []) if isinstance(t, dict)
            }
            pre_hooks = {
                h.get("name") for h in (mixin_cfg.get("preInvocationHooks") or []) if isinstance(h, dict)
            }
            if prompt_secs and "swarm_manage" in tool_names and "context_summary" in pre_hooks:
                print(
                    f"[OK] Valid agent.json ({resolved_path}, mode=agentConfig, "
                    f"native Swarm inheritance)"
                )
            else:
                print(
                    f"[WARN] agent.json ({resolved_path}) agentConfig.mixinConfig missing core "
                    f"components (promptSections={len(prompt_secs)}, "
                    f"swarm_manage={'swarm_manage' in tool_names}, "
                    f"context_summary={'context_summary' in pre_hooks})"
                )
        else:
            surface = (
                cfg_obj.get("builtinAgent", {})
                .get("defaultAgent", {})
                .get("surface")
                if isinstance(cfg_obj, dict)
                else None
            )
            if surface == "AGENT_SURFACE_HUB":
                print(f"[OK] Valid agent.json ({resolved_path}, surface=AGENT_SURFACE_HUB)")
            else:
                print(
                    f"[WARN] agent.json surface is {surface!r} (expected 'AGENT_SURFACE_HUB'; "
                    f"omitting degrades to bare BASELINE)"
                )

        sibling_md = resolved_path.parent / "agent.md"
        try:
            resolved_real = resolved_path.resolve()
            is_repo_template = (
                resolved_real == REPO_AGENT_JSON.resolve()
                or REPO_AGENTS_DIR.resolve() in resolved_real.parents
            )
        except OSError:
            is_repo_template = False
        if sibling_md.exists() and not is_repo_template:
            reinstall_cmd = r".\install.ps1" if platform.system() == "Windows" else "./install.sh"
            print(
                f"[WARN] Legacy {sibling_md} exists alongside agent.json and may shadow it! "
                f"Move it into backups/ or re-run {reinstall_cmd}"
            )

    print("\n=== [3/4] Prompt Section Drift Check ===")
    if not loaded_agents:
        print("[INFO] Skipped (agent.json unavailable).")
    elif not parsed_binaries:
        print("[INFO] Skipped (no valid binaries inspected).")
    else:
        referenced: list[str] = []
        seen_sec: set[str] = set()
        for _, agent_cfg in loaded_agents:
            for sec_name in extract_referenced_prompt_sections(agent_cfg):
                if sec_name not in seen_sec:
                    seen_sec.add(sec_name)
                    referenced.append(sec_name)

        if not referenced:
            print("[INFO] No removePromptSections / replacePromptSections configured in agent.json.")
        else:
            for bin_path, bin_data, bin_sections in parsed_binaries:
                found_details: list[str] = []
                missing: list[str] = []
                for sec_name in referenced:
                    kind = check_prompt_section_in_binary(bin_data, bin_sections, sec_name)
                    if kind is None:
                        missing.append(sec_name)
                    else:
                        found_details.append(f"{sec_name} ({kind})")
                if missing:
                    print(
                        f"[WARN] Prompt section drift in {bin_path}: missing {missing} "
                        f"(Antigravity may have renamed or removed these sections)"
                    )
                    critical_issues += 1
                else:
                    print(
                        f"[OK] Prompt sections verified in {bin_path.name} "
                        f"({len(found_details)}/{len(referenced)}): {', '.join(found_details)}"
                    )

    print("\n=== [4/4] UserSettings (config.json) Audit ===")
    wants_eager = True
    if loaded_agents:
        policies = [
            cfg.get("config", {}).get("commandExecutionPolicy")
            for _, cfg in loaded_agents
            if cfg.get("config", {}).get("commandExecutionPolicy") is not None
        ]
        if policies:
            wants_eager = any(str(p).lower() == "eager" for p in policies)
    audit_user_settings(config_path if config_path is not None else CONFIG_PATH, wants_eager=wants_eager)

    if hard_errors > 0:
        return 1
    if critical_issues > 0:
        return 2
    return 0


def main() -> int:
    if platform.system() == "Windows":
        for stream in (sys.stdout, sys.stderr):
            reconf = getattr(stream, "reconfigure", None)
            if callable(reconf):
                try:
                    reconf(errors="replace")
                except Exception:
                    pass

    parser = argparse.ArgumentParser(
        description="Patch & diagnose Antigravity binaries for JSON Custom Main Agents"
    )
    parser.add_argument(
        "action",
        choices=["patch", "unpatch", "status", "doctor"],
        nargs="?",
        default="patch",
    )
    parser.add_argument(
        "--target",
        action="append",
        default=[],
        help="Explicit binary path (repeatable)",
    )
    parser.add_argument(
        "--agent-json",
        action="append",
        default=[],
        help="Explicit agent.json path for doctor checks (repeatable)",
    )
    parser.add_argument(
        "--config",
        default=None,
        help="Explicit config.json path for doctor UserSettings audit",
    )
    args = parser.parse_args()

    explicit_targets = [Path(t).resolve() for t in args.target] if args.target else None

    if args.action == "unpatch":
        return unpatch_all(explicit_targets)

    targets = explicit_targets if explicit_targets is not None else discover_binaries()
    if args.action == "status":
        return status_binaries(targets)

    if args.action == "doctor":
        return doctor_check(
            targets,
            agent_jsons=[Path(p) for p in args.agent_json] if args.agent_json else None,
            config_path=Path(args.config) if args.config else None,
        )

    if not targets:
        print("[ERROR] Could not find Antigravity language_server or agy binary.", file=sys.stderr)
        print("        Pass --target /path/to/language_server explicitly.", file=sys.stderr)
        return 1

    errors = 0
    for t in targets:
        try:
            patch_binary(t)
        except PermissionError:
            hint = "try running as Administrator" if platform.system() == "Windows" else "try with sudo or fix ownership"
            print(f"[ERROR] Permission denied patching {t} ({hint}).", file=sys.stderr)
            errors += 1
        except Exception as e:
            print(f"[ERROR] Failed to patch {t}: {e}", file=sys.stderr)
            errors += 1
    return 1 if errors else 0


if __name__ == "__main__":
    sys.exit(main())
