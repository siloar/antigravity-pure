#!/usr/bin/env python3
"""
Comprehensive stdlib unittest suite for scripts/patch_antigravity.py.

Uses synthetic minimal 64-bit Mach-O and ELF binary fixtures (arm64 & x86_64)
so tests run identically on Linux and macOS without touching any live system binaries.
"""

from __future__ import annotations

import contextlib
import hashlib
import io
import json
import os
import platform
import struct
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from typing import Optional
from unittest import mock

REPO_ROOT = Path(__file__).resolve().parent.parent
SCRIPTS_DIR = REPO_ROOT / "scripts"
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))

import patch_antigravity as pa  # noqa: E402

FUNC_INIT = "google3/third_party/jetski/cortex/customizations/customizations.init"
FUNC_TARGET = "google3/third_party/jetski/cortex/customizations/customizations.newAgentsCustomization"

DEFAULT_RODATA = (
    b"templates/system_prompts/guidelines.tmpl\x00"
    b"templates/system_prompts/identity.tmpl\x00"
    b"templates/system_prompts/communication_style.tmpl\x00"
    b"templates/system_prompts/artifacts.tmpl\x00"
    b"templates/system_prompts/conversation_transcript.tmpl\x00"
    b"templates/system_prompts/slash_commands.tmpl\x00"
    b"templates/system_prompts/skills.tmpl\x00"
    b"terminal_sandbox\x00"
    b"featured_plugins\x00"
    b"work_efficiently\x00"
    b"messaging\x00"
    b"mcp_servers\x00"
    b"subagents\x00"
    b"subagent_reminder\x00"
    b"user_rules\x00"
    b"user_information\x00"
)


def encode_arm64_bl(pc_va: int, target_va: int) -> bytes:
    """Encode an ARM64 `BL imm26` instruction from pc_va to target_va."""
    delta = target_va - pc_va
    assert delta % 4 == 0
    imm26 = (delta >> 2) & 0x03FFFFFF
    return struct.pack("<I", 0x94000000 | imm26)


def encode_x64_call(pc_va: int, target_va: int) -> bytes:
    """Encode an x86_64 `CALL rel32` instruction from pc_va to target_va."""
    rel32 = target_va - (pc_va + 5)
    return b"\xe8" + struct.pack("<i", rel32)


def build_gopclntab(
    funcs: list[tuple[int, str]],
    text_start: int = 0,
    extra_tail: bytes = b"",
    null_terminate_names: bool = True,
) -> bytes:
    """
    Build a minimal Go 1.20+ (magic 0xFFFFFFF1) gopclntab.

    `funcs` is a list of (entryoff, func_name) ordered by entryoff.
    """
    nfunc = len(funcs)
    header_size = 72

    # Build funcname table
    name_offsets: list[int] = []
    funcnames = bytearray()
    for _, name in funcs:
        name_offsets.append(len(funcnames))
        funcnames.extend(name.encode("utf-8"))
        if null_terminate_names:
            funcnames.append(0)

    funcname_off = header_size
    # Align pcln_off to 8 bytes
    pcln_off = (funcname_off + len(funcnames) + 7) & ~7
    pad_before_pcln = pcln_off - (funcname_off + len(funcnames))

    # functab: nfunc entries of (entryoff uint32, funcoff uint32) + 1 sentinel uint32
    functab_size = nfunc * 8 + 8
    functab = bytearray()
    func_structs = bytearray()
    for idx, (entryoff, _) in enumerate(funcs):
        funcoff = functab_size + len(func_structs)
        functab.extend(struct.pack("<II", entryoff, funcoff))
        # _func header: entryOff uint32, nameOff int32
        func_structs.extend(struct.pack("<Ii", entryoff, name_offsets[idx]))

    # Sentinel end entryoff
    last_entry = funcs[-1][0] + 0x100 if funcs else 0
    functab.extend(struct.pack("<II", last_entry, 0))

    header = bytearray()
    header.extend(struct.pack("<IBBBB", 0xFFFFFFF1, 0, 0, 4, 8))
    header.extend(
        struct.pack(
            "<QQQQQQQQ",
            nfunc,
            0,  # nfiles
            text_start,
            funcname_off,
            0,  # cu_off
            0,  # filetab_off
            0,  # pctab_off
            pcln_off,
        )
    )
    assert len(header) == header_size

    out = bytearray()
    out.extend(header)
    out.extend(funcnames)
    out.extend(b"\x00" * pad_before_pcln)
    out.extend(functab)
    out.extend(func_structs)
    out.extend(extra_tail)
    return bytes(out)


def build_synthetic_macho(
    arch: str,
    text_bytes: bytes,
    gopclntab_bytes: bytes,
    rodata_bytes: bytes = DEFAULT_RODATA,
    text_va: int = 0x100001000,
    include_data_const_rodata: bool = True,
) -> bytes:
    """Build a minimal valid 64-bit Mach-O binary with __TEXT and optional __DATA_CONST segments."""
    cputype = 0x0100000C if arch == "arm64" else 0x01000007

    # __TEXT has 3 sections: __text, __rodata, __lrodata_gopcln
    text_nsects = 3
    text_cmdsize = 72 + text_nsects * 80

    # Optional __DATA_CONST with 1 empty/dummy __rodata section (tests duplicate section name precedence!)
    dc_nsects = 1 if include_data_const_rodata else 0
    dc_cmdsize = (72 + dc_nsects * 80) if include_data_const_rodata else 0

    ncmds = 2 if include_data_const_rodata else 1
    sizeofcmds = text_cmdsize + dc_cmdsize

    # File offsets (aligned to 16 bytes)
    cur_off = (32 + sizeofcmds + 15) & ~15
    text_foff = cur_off
    cur_off = (text_foff + len(text_bytes) + 15) & ~15
    rodata_foff = cur_off
    cur_off = (rodata_foff + len(rodata_bytes) + 15) & ~15
    pcln_foff = cur_off
    cur_off = (pcln_foff + len(gopclntab_bytes) + 15) & ~15
    dc_rodata_bytes = b"dummy_data_const_without_sections\x00"
    dc_foff = cur_off

    rodata_va = text_va + (rodata_foff - text_foff)
    pcln_va = text_va + (pcln_foff - text_foff)
    dc_va = text_va + (dc_foff - text_foff)

    def pack_section(sname: str, sgname: str, addr: int, size: int, foff: int) -> bytes:
        return struct.pack(
            "<16s16sQQIIIIIIII",
            sname.encode("ascii").ljust(16, b"\x00"),
            sgname.encode("ascii").ljust(16, b"\x00"),
            addr,
            size,
            foff,
            4,  # align
            0,  # reloff
            0,  # nreloc
            0,  # flags
            0,
            0,
            0,
        )

    def pack_segment(sgname: str, vmaddr: int, vmsize: int, fileoff: int, filesize: int, nsects: int, cmdsize: int) -> bytes:
        return struct.pack(
            "<II16sQQQQIIII",
            0x19,  # LC_SEGMENT_64
            cmdsize,
            sgname.encode("ascii").ljust(16, b"\x00"),
            vmaddr,
            vmsize,
            fileoff,
            filesize,
            5,
            5,
            nsects,
            0,
        )

    header = struct.pack(
        "<IIIIIIII",
        0xFEEDFACF,
        cputype,
        0,
        2,  # MH_EXECUTE
        ncmds,
        sizeofcmds,
        0,
        0,
    )

    cmds = bytearray()
    cmds.extend(pack_segment("__TEXT", text_va, cur_off, 0, cur_off, text_nsects, text_cmdsize))
    cmds.extend(pack_section("__text", "__TEXT", text_va, len(text_bytes), text_foff))
    cmds.extend(pack_section("__rodata", "__TEXT", rodata_va, len(rodata_bytes), rodata_foff))
    cmds.extend(pack_section("__lrodata_gopcln", "__TEXT", pcln_va, len(gopclntab_bytes), pcln_foff))

    if include_data_const_rodata:
        cmds.extend(pack_segment("__DATA_CONST", dc_va, len(dc_rodata_bytes), dc_foff, len(dc_rodata_bytes), 1, dc_cmdsize))
        cmds.extend(pack_section("__rodata", "__DATA_CONST", dc_va, len(dc_rodata_bytes), dc_foff))

    assert len(cmds) == sizeofcmds

    total_len = dc_foff + (len(dc_rodata_bytes) if include_data_const_rodata else 0)
    buf = bytearray(total_len)
    buf[0:32] = header
    buf[32:32 + sizeofcmds] = cmds
    buf[text_foff:text_foff + len(text_bytes)] = text_bytes
    buf[rodata_foff:rodata_foff + len(rodata_bytes)] = rodata_bytes
    buf[pcln_foff:pcln_foff + len(gopclntab_bytes)] = gopclntab_bytes
    if include_data_const_rodata:
        buf[dc_foff:dc_foff + len(dc_rodata_bytes)] = dc_rodata_bytes
    return bytes(buf)


def build_synthetic_elf(
    arch: str,
    text_bytes: bytes,
    gopclntab_bytes: bytes,
    rodata_bytes: bytes = DEFAULT_RODATA,
    text_va: int = 0x401000,
    shstr_null_terminated: bool = True,
) -> bytes:
    """Build a minimal valid 64-bit little-endian ELF binary."""
    e_machine = 0xB7 if arch == "arm64" else 0x3E

    # Build .shstrtab
    shstr = bytearray(b"\x00")
    sh_names: dict[str, int] = {"": 0}
    sec_order = [".text", ".rodata", ".gopclntab", ".shstrtab"]
    for idx, sname in enumerate(sec_order):
        sh_names[sname] = len(shstr)
        shstr.extend(sname.encode("ascii"))
        if shstr_null_terminated or idx < len(sec_order) - 1:
            shstr.append(0)
    shstr_bytes = bytes(shstr)

    # Layout: [64-byte ELF header][.text][.rodata][.gopclntab][.shstrtab][5 section headers (5 * 64)]
    cur = 64
    text_foff = cur
    cur = (text_foff + len(text_bytes) + 15) & ~15
    rodata_foff = cur
    cur = (rodata_foff + len(rodata_bytes) + 15) & ~15
    pcln_foff = cur
    cur = (pcln_foff + len(gopclntab_bytes) + 15) & ~15
    shstr_foff = cur
    cur = (shstr_foff + len(shstr_bytes) + 15) & ~15
    shoff = cur

    rodata_va = text_va + (rodata_foff - text_foff)
    pcln_va = text_va + (pcln_foff - text_foff)

    e_shnum = 5
    e_shentsize = 64
    e_shstrndx = 4

    ehdr = bytearray(64)
    ehdr[0:16] = b"\x7fELF\x02\x01\x01" + b"\x00" * 9
    struct.pack_into("<HHIQQQIHHHHHH", ehdr, 16, 2, e_machine, 1, text_va, 0, shoff, 0, 64, 0, 0, e_shentsize, e_shnum, e_shstrndx)

    def pack_shdr(name_off: int, sh_type: int, addr: int, offset: int, size: int) -> bytes:
        return struct.pack("<IIQQQQIIQQ", name_off, sh_type, 0, addr, offset, size, 0, 0, 16, 0)

    shdrs = bytearray()
    shdrs.extend(pack_shdr(0, 0, 0, 0, 0))
    shdrs.extend(pack_shdr(sh_names[".text"], 1, text_va, text_foff, len(text_bytes)))
    shdrs.extend(pack_shdr(sh_names[".rodata"], 1, rodata_va, rodata_foff, len(rodata_bytes)))
    shdrs.extend(pack_shdr(sh_names[".gopclntab"], 1, pcln_va, pcln_foff, len(gopclntab_bytes)))
    shdrs.extend(pack_shdr(sh_names[".shstrtab"], 3, 0, shstr_foff, len(shstr_bytes)))

    buf = bytearray(shoff + len(shdrs))
    buf[0:64] = ehdr
    buf[text_foff:text_foff + len(text_bytes)] = text_bytes
    buf[rodata_foff:rodata_foff + len(rodata_bytes)] = rodata_bytes
    buf[pcln_foff:pcln_foff + len(gopclntab_bytes)] = gopclntab_bytes
    buf[shstr_foff:shstr_foff + len(shstr_bytes)] = shstr_bytes
    buf[shoff:shoff + len(shdrs)] = shdrs
    return bytes(buf)


def build_arm64_fixture(
    fmt: str = "elf",
    pre_insns: Optional[list[int]] = None,
    text_prefix_size: int = 0,
    use_text_start: bool = True,
    extra_call: bool = False,
    omit_call: bool = False,
    init_padding_before_call: int = 0x10,
    rodata_bytes: bytes = DEFAULT_RODATA,
    extra_pcln_tail: bytes = b"third_party/jetski/cortex/mixins/featured_plugins_section.go\x00",
    null_terminate_names: bool = True,
) -> bytes:
    """Build a synthetic ARM64 Mach-O or ELF binary with configurable instructions before BL."""
    if pre_insns is None:
        pre_insns = [pa.ARM64_MOV_X0_XZR]

    text_va = 0x100001000 if fmt == "macho" else 0x401000
    go_text_va = text_va + text_prefix_size
    init_entryoff = 0x40
    # Leave plenty of room for init function (supports >0x4000 test)
    init_size = max(0x100, init_padding_before_call + 0x80)
    target_entryoff = init_entryoff + init_size
    text_total = text_prefix_size + target_entryoff + 0x40

    text = bytearray(b"\x1f\x20\x03\xd5" * (text_total // 4))  # fill with ARM64 NOPs
    init_va = go_text_va + init_entryoff
    target_va = go_text_va + target_entryoff

    init_text_off = text_prefix_size + init_entryoff
    call_rel = init_padding_before_call + len(pre_insns) * 4
    for idx, insn in enumerate(pre_insns):
        pos = init_text_off + init_padding_before_call + idx * 4
        struct.pack_into("<I", text, pos, insn)

    if not omit_call:
        bl = encode_arm64_bl(init_va + call_rel, target_va)
        text[init_text_off + call_rel:init_text_off + call_rel + 4] = bl
    if extra_call:
        call2_rel = call_rel + 0x10
        struct.pack_into("<I", text, init_text_off + call2_rel - 4, pa.ARM64_MOV_X0_XZR)
        bl2 = encode_arm64_bl(init_va + call2_rel, target_va)
        text[init_text_off + call2_rel:init_text_off + call2_rel + 4] = bl2

    # First Go function at entryoff 0 (runtime.text stub)
    funcs = [
        (0, "runtime.text"),
        (init_entryoff, FUNC_INIT),
        (target_entryoff, FUNC_TARGET),
    ]
    text_start = go_text_va if use_text_start else 0
    pcln = build_gopclntab(
        funcs,
        text_start=text_start,
        extra_tail=extra_pcln_tail,
        null_terminate_names=null_terminate_names,
    )

    if fmt == "macho":
        return build_synthetic_macho("arm64", bytes(text), pcln, rodata_bytes=rodata_bytes, text_va=text_va)
    return build_synthetic_elf("arm64", bytes(text), pcln, rodata_bytes=rodata_bytes, text_va=text_va)


def build_x64_fixture(
    fmt: str = "elf",
    pre_bytes: bytes = pa.X64_XOR_EAX_EAX_31,
    text_prefix_size: int = 0,
    use_text_start: bool = True,
    extra_call: bool = False,
    omit_call: bool = False,
    init_padding_before_call: int = 0x10,
    rodata_bytes: bytes = DEFAULT_RODATA,
    extra_pcln_tail: bytes = b"third_party/jetski/cortex/mixins/featured_plugins_section.go\x00",
) -> bytes:
    """Build a synthetic x86_64 Mach-O or ELF binary with configurable bytes before CALL."""
    text_va = 0x100001000 if fmt == "macho" else 0x401000
    go_text_va = text_va + text_prefix_size
    init_entryoff = 0x40
    init_size = max(0x100, init_padding_before_call + 0x80)
    target_entryoff = init_entryoff + init_size
    text_total = text_prefix_size + target_entryoff + 0x40

    text = bytearray(b"\x90" * text_total)  # x86_64 NOP fill
    init_va = go_text_va + init_entryoff
    target_va = go_text_va + target_entryoff

    init_text_off = text_prefix_size + init_entryoff
    # Put a non-NOP marker right before pre_bytes so NOP-skipping tests are realistic
    text[init_text_off + init_padding_before_call - 1] = 0xCC  # int3 boundary
    text[init_text_off + init_padding_before_call:init_text_off + init_padding_before_call + len(pre_bytes)] = pre_bytes
    call_rel = init_padding_before_call + len(pre_bytes)

    if not omit_call:
        call_bytes = encode_x64_call(init_va + call_rel, target_va)
        text[init_text_off + call_rel:init_text_off + call_rel + 5] = call_bytes
    if extra_call:
        call2_rel = call_rel + 0x10
        text[init_text_off + call2_rel - 2:init_text_off + call2_rel] = pa.X64_XOR_EAX_EAX_31
        call2_bytes = encode_x64_call(init_va + call2_rel, target_va)
        text[init_text_off + call2_rel:init_text_off + call2_rel + 5] = call2_bytes

    funcs = [
        (0, "runtime.text"),
        (init_entryoff, FUNC_INIT),
        (target_entryoff, FUNC_TARGET),
    ]
    text_start = go_text_va if use_text_start else 0
    pcln = build_gopclntab(funcs, text_start=text_start, extra_tail=extra_pcln_tail)

    if fmt == "macho":
        return build_synthetic_macho("x86_64", bytes(text), pcln, rodata_bytes=rodata_bytes, text_va=text_va)
    return build_synthetic_elf("x86_64", bytes(text), pcln, rodata_bytes=rodata_bytes, text_va=text_va)


class TestBinaryParsingAndInstructionMatching(unittest.TestCase):
    def test_macho_arm64_and_x64_text_start_zero_fallback(self) -> None:
        data_arm = build_arm64_fixture(fmt="macho", use_text_start=False)
        info_arm = pa.find_patch_site(data_arm)
        self.assertEqual(info_arm["fmt"], "macho")
        self.assertEqual(info_arm["arch"], "arm64")
        self.assertEqual(info_arm["state"], "unpatched")
        self.assertEqual(info_arm["current_bytes"], struct.pack("<I", pa.ARM64_MOV_X0_XZR))
        self.assertEqual(info_arm["patched_bytes"], struct.pack("<I", pa.ARM64_MOV_X0_1))

        data_x64 = build_x64_fixture(fmt="macho", use_text_start=False)
        info_x64 = pa.find_patch_site(data_x64)
        self.assertEqual(info_x64["fmt"], "macho")
        self.assertEqual(info_x64["arch"], "x86_64")
        self.assertEqual(info_x64["state"], "unpatched")
        self.assertEqual(info_x64["current_bytes"], pa.X64_XOR_EAX_EAX_31)
        self.assertEqual(info_x64["patched_bytes"], pa.X64_MOV_AL_1)

    def test_elf_nonzero_text_prefix_before_pc_header_text_start(self) -> None:
        """Externally-linked ELF where crt1.o precedes Go's runtime.text (textStart > .text sh_addr)."""
        for arch, builder in [("arm64", build_arm64_fixture), ("x86_64", build_x64_fixture)]:
            with self.subTest(arch=arch):
                data = builder(fmt="elf", text_prefix_size=0x280, use_text_start=True)
                info = pa.find_patch_site(data)
                self.assertEqual(info["fmt"], "elf")
                self.assertEqual(info["arch"], arch)
                self.assertEqual(info["state"], "unpatched")
                # Verify offset actually points inside the post-prefix Go text region
                _, _, sections = pa.parse_binary_sections(data)
                _, _, text_foff = sections[".text"]
                self.assertGreaterEqual(info["offset"], text_foff + 0x280)

    def test_large_init_function_beyond_old_0x4000_cap(self) -> None:
        data = build_arm64_fixture(fmt="elf", init_padding_before_call=0x4800)
        info = pa.find_patch_site(data)
        self.assertEqual(info["state"], "unpatched")

    def test_arm64_all_unpatched_and_patched_encodings(self) -> None:
        unpatched_cases = [
            (pa.ARM64_MOV_X0_XZR, pa.ARM64_MOV_X0_1),
            (pa.ARM64_MOV_W0_WZR, pa.ARM64_MOV_W0_1),
            (pa.ARM64_MOVZ_X0_0, pa.ARM64_MOV_X0_1),
            (pa.ARM64_MOVZ_W0_0, pa.ARM64_MOV_W0_1),
        ]
        for orig_insn, expected_patched in unpatched_cases:
            with self.subTest(orig=hex(orig_insn)):
                data = build_arm64_fixture(fmt="elf", pre_insns=[orig_insn])
                info = pa.find_patch_site(data)
                self.assertEqual(info["state"], "unpatched")
                self.assertEqual(info["current_bytes"], struct.pack("<I", orig_insn))
                self.assertEqual(info["patched_bytes"], struct.pack("<I", expected_patched))

        for patched_insn in (pa.ARM64_MOV_X0_1, pa.ARM64_MOV_W0_1):
            with self.subTest(patched=hex(patched_insn)):
                data = build_arm64_fixture(fmt="elf", pre_insns=[patched_insn])
                info = pa.find_patch_site(data)
                self.assertEqual(info["state"], "patched")

    def test_arm64_scanback_up_to_3_insns_and_barriers(self) -> None:
        # Non-clobbering scheduled instructions (MOV X1, #5; STR X0, [SP]) -> MUST find at d-12
        mov_x1_5 = 0xD28000A1
        str_x0_sp = 0xF90003E0
        data_ok = build_arm64_fixture(fmt="elf", pre_insns=[pa.ARM64_MOV_X0_XZR, mov_x1_5, str_x0_sp])
        info_ok = pa.find_patch_site(data_ok)
        self.assertEqual(info_ok["state"], "unpatched")
        self.assertEqual(info_ok["current_bytes"], struct.pack("<I", pa.ARM64_MOV_X0_XZR))

        # 4 instructions away -> exceeds max 3-insn window -> MUST fail
        data_too_far = build_arm64_fixture(
            fmt="elf", pre_insns=[pa.ARM64_MOV_X0_XZR, mov_x1_5, mov_x1_5, mov_x1_5]
        )
        with self.assertRaises(RuntimeError):
            pa.find_patch_site(data_too_far)

        # Intervening branch (B.eq +8 = 0x54000040) -> MUST stop and fail
        b_eq = 0x54000040
        data_branch = build_arm64_fixture(fmt="elf", pre_insns=[pa.ARM64_MOV_X0_XZR, b_eq])
        with self.assertRaises(RuntimeError):
            pa.find_patch_site(data_branch)

        # Intervening write to X0 (MOVZ X0, #2 = 0xD2800040; LDR X0, [SP] = 0xF94003E0) -> MUST stop and fail
        for clobber in (0xD2800040, 0xF94003E0, 0x91000400):
            with self.subTest(clobber=hex(clobber)):
                data_clobber = build_arm64_fixture(fmt="elf", pre_insns=[pa.ARM64_MOV_X0_XZR, clobber])
                with self.assertRaises(RuntimeError):
                    pa.find_patch_site(data_clobber)

    def test_x64_all_encodings_and_exact_length(self) -> None:
        cases = [
            (pa.X64_XOR_EAX_EAX_31, "unpatched", pa.X64_MOV_AL_1, 2),
            (pa.X64_XOR_EAX_EAX_33, "unpatched", pa.X64_MOV_AL_1, 2),
            (pa.X64_MOV_AL_1, "patched", pa.X64_MOV_AL_1, 2),
            (pa.X64_MOV_EAX_0, "unpatched", pa.X64_MOV_EAX_1, 5),
            (pa.X64_MOV_EAX_1, "patched", pa.X64_MOV_EAX_1, 5),
            (pa.X64_XOR_EAX_EAX_31 + b"\x90", "unpatched", pa.X64_MOV_AL_1, 2),
        ]
        for pre, expected_state, expected_patched, expected_len in cases:
            with self.subTest(pre=pre.hex()):
                data = build_x64_fixture(fmt="elf", pre_bytes=pre)
                info = pa.find_patch_site(data)
                self.assertEqual(info["state"], expected_state)
                self.assertEqual(len(info["current_bytes"]), expected_len)
                self.assertEqual(len(info["patched_bytes"]), expected_len)
                self.assertEqual(info["patched_bytes"], expected_patched)

        # Unexpected bytes before CALL -> MUST fail
        bad = build_x64_fixture(fmt="elf", pre_bytes=b"\x48\x89\xd8")  # mov rax, rbx
        with self.assertRaises(RuntimeError):
            pa.find_patch_site(bad)

    def test_single_site_uniqueness_strict(self) -> None:
        # 0 call sites
        with self.assertRaisesRegex(RuntimeError, "not found"):
            pa.find_patch_site(build_arm64_fixture(fmt="elf", omit_call=True))
        with self.assertRaisesRegex(RuntimeError, "not found"):
            pa.find_patch_site(build_x64_fixture(fmt="elf", omit_call=True))

        # 2 call sites (ambiguous) -> MUST reject
        with self.assertRaisesRegex(RuntimeError, "Expected exactly 1"):
            pa.find_patch_site(build_arm64_fixture(fmt="elf", extra_call=True))
        with self.assertRaisesRegex(RuntimeError, "Expected exactly 1"):
            pa.find_patch_site(build_x64_fixture(fmt="elf", extra_call=True))

    def test_malformed_binary_guards(self) -> None:
        # Mach-O with cmdsize == 0 must raise instead of looping forever
        bad_macho = struct.pack("<IIIIIIII", 0xFEEDFACF, 0x0100000C, 0, 2, 1, 16, 0, 0) + struct.pack("<II", 0x19, 0) + b"\x00" * 16
        with self.assertRaisesRegex(RuntimeError, "Invalid Mach-O load command size"):
            pa.parse_binary_sections(bad_macho)

        # Mach-O with sizeofcmds > file size
        trunc_macho = struct.pack("<IIIIIIII", 0xFEEDFACF, 0x0100000C, 0, 2, 1, 9999, 0, 0)
        with self.assertRaisesRegex(RuntimeError, "exceed file size"):
            pa.parse_binary_sections(trunc_macho)

        # Missing null terminator in gopclntab funcname (last funcname at EOF with no trailing \x00)
        # Ensure parser slices cleanly to len(pc) instead of pc[start:-1] dropping the last char.
        text_va = 0x401000
        init_va = text_va + 0x40
        target_va = text_va + 0x100
        text = bytearray(b"\x1f\x20\x03\xd5" * 0x80)
        struct.pack_into("<I", text, 0x50, pa.ARM64_MOV_X0_XZR)
        text[0x54:0x58] = encode_arm64_bl(init_va + 0x14, target_va)
        # Put funcnames AFTER functab/structs so the final func name has no \x00 before EOF
        pcln_custom = bytearray(72)
        struct.pack_into("<IBBBB", pcln_custom, 0, 0xFFFFFFF1, 0, 0, 4, 8)
        pcln_off = 72
        functab_sz = 3 * 8 + 8
        func_structs_sz = 3 * 8
        funcname_off = pcln_off + functab_sz + func_structs_sz
        names_blob = b"runtime.text\x00" + FUNC_INIT.encode("utf-8") + b"\x00" + FUNC_TARGET.encode("utf-8")
        # Notice: NO trailing \x00 after FUNC_TARGET!
        struct.pack_into("<QQQQQQQQ", pcln_custom, 8, 3, 0, text_va, funcname_off, 0, 0, 0, pcln_off)
        n_offs = [0, len(b"runtime.text\x00"), len(b"runtime.text\x00") + len(FUNC_INIT) + 1]
        entries = [0, 0x40, 0x100]
        for idx, eoff in enumerate(entries):
            pcln_custom.extend(struct.pack("<II", eoff, functab_sz + idx * 8))
        pcln_custom.extend(struct.pack("<II", 0x140, 0))
        for idx, eoff in enumerate(entries):
            pcln_custom.extend(struct.pack("<Ii", eoff, n_offs[idx]))
        pcln_custom.extend(names_blob)
        elf_nonull_pcln = build_synthetic_elf("arm64", bytes(text), bytes(pcln_custom), text_va=text_va)
        info_nonull = pa.find_patch_site(elf_nonull_pcln)
        self.assertEqual(info_nonull["state"], "unpatched")

        # Verify ELF shstr without trailing null still parses safely (no [-1] slice truncation!)
        elf_nonull_shstr = build_synthetic_elf(
            "arm64",
            b"\x00" * 64,
            b"\x00" * 80,
            shstr_null_terminated=False,
        )
        fmt, arch, sections = pa.parse_binary_sections(elf_nonull_shstr)
        self.assertEqual((fmt, arch), ("elf", "arm64"))
        self.assertIn(".shstrtab", sections)


class TestPatchLifecycleAndSafety(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.backup_dir = self.root / "backups"
        self.orig_backup_dir = pa.BACKUP_DIR
        pa.BACKUP_DIR = self.backup_dir

    def tearDown(self) -> None:
        pa.BACKUP_DIR = self.orig_backup_dir
        self.tmp.cleanup()

    def test_full_patch_status_idempotent_unpatch_cycle_elf(self) -> None:
        for arch, builder in [("arm64", build_arm64_fixture), ("x86_64", build_x64_fixture)]:
            with self.subTest(arch=arch):
                bin_path = self.root / f"language_server_{arch}"
                orig_bytes = builder(fmt="elf", text_prefix_size=0x100, use_text_start=True)
                bin_path.write_bytes(orig_bytes)
                os.chmod(bin_path, 0o755)

                # Initial status -> 2 (unpatched)
                with contextlib.redirect_stdout(io.StringIO()):
                    self.assertEqual(pa.status_binaries([bin_path]), 2)

                # Patch
                with contextlib.redirect_stdout(io.StringIO()):
                    res1 = pa.patch_binary(bin_path)
                self.assertEqual(res1, "patched")
                patched_bytes = bin_path.read_bytes()
                self.assertNotEqual(patched_bytes, orig_bytes)
                self.assertEqual(len(patched_bytes), len(orig_bytes))

                # Verify metadata has distinct orig_sha256 & patched_sha256
                key = pa.backup_key_for(bin_path)
                meta_path = self.backup_dir / f"{key}.meta.json"
                bak_path = self.backup_dir / f"{key}.orig"
                self.assertTrue(meta_path.exists())
                self.assertTrue(bak_path.exists())
                meta = json.loads(meta_path.read_text(encoding="utf-8"))
                self.assertEqual(meta["orig_sha256"], hashlib.sha256(orig_bytes).hexdigest())
                self.assertEqual(meta["patched_sha256"], hashlib.sha256(patched_bytes).hexdigest())
                self.assertNotEqual(meta["orig_sha256"], meta["patched_sha256"])

                # Status -> 0 (patched)
                with contextlib.redirect_stdout(io.StringIO()):
                    self.assertEqual(pa.status_binaries([bin_path]), 0)

                # Idempotent patch
                with contextlib.redirect_stdout(io.StringIO()):
                    res2 = pa.patch_binary(bin_path)
                self.assertEqual(res2, "already_patched")
                self.assertEqual(bin_path.read_bytes(), patched_bytes)

                # Unpatch targeting specifically this binary
                with contextlib.redirect_stdout(io.StringIO()):
                    rc = pa.unpatch_all([bin_path])
                self.assertEqual(rc, 0)
                self.assertEqual(bin_path.read_bytes(), orig_bytes)
                # Backups MUST NOT be deleted by unpatch (uninstall.sh cleans them on rc==0)
                self.assertTrue(bak_path.exists())
                self.assertTrue(meta_path.exists())

                # Unpatch again when already original -> still 0
                with contextlib.redirect_stdout(io.StringIO()):
                    self.assertEqual(pa.unpatch_all([bin_path]), 0)

    def test_unpatch_target_filtering_and_error_codes(self) -> None:
        bin_a = self.root / "bin_a"
        bin_b = self.root / "bin_b"
        orig_a = build_arm64_fixture(fmt="elf")
        orig_b = build_x64_fixture(fmt="elf")
        bin_a.write_bytes(orig_a)
        bin_b.write_bytes(orig_b)

        with contextlib.redirect_stdout(io.StringIO()):
            pa.patch_binary(bin_a)
            pa.patch_binary(bin_b)

        # Unpatch only bin_a -> bin_b stays patched
        with contextlib.redirect_stdout(io.StringIO()):
            self.assertEqual(pa.unpatch_all([bin_a]), 0)
        self.assertEqual(bin_a.read_bytes(), orig_a)
        self.assertEqual(pa.find_patch_site(bin_b.read_bytes())["state"], "patched")

        # Corrupt bin_b's backup -> unpatch MUST return 1 and leave bin_b untouched
        key_b = pa.backup_key_for(bin_b)
        bak_b = self.backup_dir / f"{key_b}.orig"
        bak_b.write_bytes(b"corrupted backup bytes")
        with contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()):
            self.assertEqual(pa.unpatch_all([bin_b]), 1)

        # Missing backup -> MUST return 1
        bak_b.unlink()
        with contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()):
            self.assertEqual(pa.unpatch_all([bin_b]), 1)

        # Re-patch bin_a, then mutate bin_a externally while still patched -> hash mismatch returns 1
        with contextlib.redirect_stdout(io.StringIO()):
            pa.patch_binary(bin_a)
        bin_a.write_bytes(bin_a.read_bytes() + b"\x00" * 16)
        with contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()):
            self.assertEqual(pa.unpatch_all([bin_a]), 1)

        # Replace bin_a with a newer unpatched official binary -> unpatch returns 0 and leaves it untouched
        newer_official = build_arm64_fixture(fmt="elf", pre_insns=[pa.ARM64_MOVZ_X0_0])
        bin_a.write_bytes(newer_official)
        with contextlib.redirect_stdout(io.StringIO()):
            self.assertEqual(pa.unpatch_all([bin_a]), 0)
        self.assertEqual(bin_a.read_bytes(), newer_official)

    def test_failed_codesign_never_overwrites_existing_valid_backup(self) -> None:
        bin_path = self.root / "language_server"
        orig_bytes = build_arm64_fixture(fmt="macho", use_text_start=False)
        bin_path.write_bytes(orig_bytes)

        key = pa.backup_key_for(bin_path)
        self.backup_dir.mkdir(parents=True, exist_ok=True)
        existing_bak = self.backup_dir / f"{key}.orig"
        sentinel = b"PREVIOUS_VALID_BACKUP_BYTES"
        existing_bak.write_bytes(sentinel)

        with mock.patch.object(pa.platform, "system", return_value="Darwin"), \
             mock.patch.object(pa, "extract_codesign_identifier", return_value="language_server"), \
             mock.patch.object(pa, "codesign_macho", side_effect=subprocess.CalledProcessError(1, "codesign")):
            with self.assertRaises(subprocess.CalledProcessError):
                pa.patch_binary(bin_path)

        # Both target and existing backup must remain untouched!
        self.assertEqual(bin_path.read_bytes(), orig_bytes)
        self.assertEqual(existing_bak.read_bytes(), sentinel)


class TestMacOSCodesignHandling(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.backup_dir = self.root / "backups"
        self.orig_backup_dir = pa.BACKUP_DIR
        pa.BACKUP_DIR = self.backup_dir

    def tearDown(self) -> None:
        pa.BACKUP_DIR = self.orig_backup_dir
        self.tmp.cleanup()

    def test_codesign_preserves_identifier_and_xml_entitlements_with_fallback(self) -> None:
        bin_path = self.root / "language_server"
        bin_path.write_bytes(build_arm64_fixture(fmt="macho", use_text_start=False))

        calls: list[list[str]] = []
        ent_xml = b'<?xml version="1.0" encoding="UTF-8"?><plist version="1.0"><dict/></plist>'

        def fake_run(cmd: list[str], **kwargs: object) -> subprocess.CompletedProcess:
            calls.append(cmd)
            if cmd[:2] == ["codesign", "-dv"]:
                return subprocess.CompletedProcess(
                    cmd, 0, stdout=b"", stderr=b"Executable=x\nIdentifier=language_server\n"
                )
            if "--xml" in cmd:
                # Simulate older macOS where --xml fails -> must fallback to :-
                return subprocess.CompletedProcess(cmd, 1, stdout=b"", stderr=b"unknown option --xml")
            if ":-" in cmd:
                return subprocess.CompletedProcess(cmd, 0, stdout=ent_xml, stderr=b"")
            return subprocess.CompletedProcess(cmd, 0, stdout=b"", stderr=b"")

        with mock.patch.object(pa.platform, "system", return_value="Darwin"), \
             mock.patch.object(pa.subprocess, "run", side_effect=fake_run), \
             contextlib.redirect_stdout(io.StringIO()):
            res = pa.patch_binary(bin_path)

        self.assertEqual(res, "patched")
        # Confirm -i language_server and --entitlements were passed to codesign --force
        sign_cmds = [c for c in calls if "--force" in c]
        self.assertEqual(len(sign_cmds), 1)
        self.assertIn("-i", sign_cmds[0])
        self.assertEqual(sign_cmds[0][sign_cmds[0].index("-i") + 1], "language_server")
        self.assertIn("--entitlements", sign_cmds[0])
        # Confirm --xml was attempted first before fallback :-
        ent_cmds = [c for c in calls if "--entitlements" in c and "-d" in c]
        self.assertEqual(len(ent_cmds), 2)
        self.assertIn("--xml", ent_cmds[0])
        self.assertIn(":-", ent_cmds[1])

        meta = json.loads((self.backup_dir / f"{pa.backup_key_for(bin_path)}.meta.json").read_text(encoding="utf-8"))
        self.assertEqual(meta["orig_identifier"], "language_server")

    def test_corrupted_identifier_detected_by_status_and_repaired_by_patch(self) -> None:
        bin_path = self.root / "agy"
        orig_bytes = build_arm64_fixture(fmt="macho", use_text_start=False)
        patched_bytes = build_arm64_fixture(fmt="macho", pre_insns=[pa.ARM64_MOV_X0_1], use_text_start=False)
        bin_path.write_bytes(patched_bytes)

        # Create backup & meta simulating a v1.1-patched binary whose Identifier was corrupted to ".agy.pure"
        self.backup_dir.mkdir(parents=True, exist_ok=True)
        key = pa.backup_key_for(bin_path)
        bak_path = self.backup_dir / f"{key}.orig"
        meta_path = self.backup_dir / f"{key}.meta.json"
        bak_path.write_bytes(orig_bytes)
        orig_sha = hashlib.sha256(orig_bytes).hexdigest()
        meta_path.write_text(
            json.dumps(
                {
                    "path": str(bin_path),
                    "arch": "arm64",
                    "fmt": "macho",
                    "offset": 0,
                    "orig_sha256": orig_sha,
                    "patched_sha256": hashlib.sha256(patched_bytes).hexdigest(),
                    "backup_file": str(bak_path),
                }
            ),
            encoding="utf-8",
        )

        signed_with: list[str] = []

        def fake_run(cmd: list[str], **kwargs: object) -> subprocess.CompletedProcess:
            if cmd[:2] == ["codesign", "-dv"]:
                if cmd[2] == str(bak_path):
                    return subprocess.CompletedProcess(cmd, 0, stdout=b"", stderr=b"Identifier=cli\n")
                return subprocess.CompletedProcess(cmd, 0, stdout=b"", stderr=b"Identifier=.agy.pure\n")
            if "--xml" in cmd:
                return subprocess.CompletedProcess(cmd, 0, stdout=b"", stderr=b"")
            if "--force" in cmd:
                signed_with.append(cmd[cmd.index("-i") + 1])
                # Simulate signature modification altering the file bytes slightly
                target_tmp = Path(cmd[-1])
                target_tmp.write_bytes(target_tmp.read_bytes() + b"\x00\x00\x00\x00")
            return subprocess.CompletedProcess(cmd, 0, stdout=b"", stderr=b"")

        with mock.patch.object(pa.platform, "system", return_value="Darwin"), \
             mock.patch.object(pa.subprocess, "run", side_effect=fake_run):
            # status MUST return 2 on corrupted Identifier
            buf = io.StringIO()
            with contextlib.redirect_stdout(buf):
                self.assertEqual(pa.status_binaries([bin_path]), 2)
            self.assertIn("CORRUPT", buf.getvalue())

            # patch MUST repair in place using `cli` recovered from backup_bin
            out = io.StringIO()
            with contextlib.redirect_stdout(out):
                res = pa.patch_binary(bin_path)
            self.assertEqual(res, "repaired")
            self.assertIn("[OK] Repaired codesign Identifier", out.getvalue())

        self.assertEqual(signed_with, ["cli"])
        new_meta = json.loads(meta_path.read_text(encoding="utf-8"))
        # orig_sha256 MUST stay immutable; patched_sha256 & orig_identifier updated
        self.assertEqual(new_meta["orig_sha256"], orig_sha)
        self.assertEqual(new_meta["orig_identifier"], "cli")
        self.assertEqual(new_meta["patched_sha256"], pa.sha256_file(bin_path))

    def test_identifier_fallback_when_corrupted_and_no_backup(self) -> None:
        agy_path = self.root / "agy"
        ls_path = self.root / "language_server"
        with mock.patch.object(pa, "extract_codesign_identifier", return_value=".agy.pure"):
            self.assertEqual(pa.resolve_codesign_identifier(agy_path, backup_bin=None), "cli")
            self.assertEqual(pa.resolve_codesign_identifier(ls_path, backup_bin=None), "language_server")


class TestDoctorChecks(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.agent_dir = self.root / "pure"
        self.agent_dir.mkdir(parents=True, exist_ok=True)
        self.agent_json = self.agent_dir / "agent.json"
        self.config_json = self.root / "config.json"

        self.agent_json.write_text(
            json.dumps(
                {
                    "name": "pure",
                    "mainAgent": True,
                    "config": {
                        "builtinAgent": {
                            "defaultAgent": {
                                "isInteractive": True,
                                "surface": "AGENT_SURFACE_HUB",
                            }
                        },
                        "commandExecutionPolicy": "eager",
                        "cascadeConfig": {
                            "plannerConfig": {
                                "promptSectionCustomizationConfig": {
                                    "removePromptSections": [
                                        "guidelines",
                                        "terminal_sandbox",
                                        "featured_plugins",
                                    ],
                                    "replacePromptSections": [
                                        {"title": "identity", "content": "<identity>ok</identity>"},
                                        {"title": "communication_style", "content": "<communication_style>ok</communication_style>"},
                                    ],
                                    "addPromptSections": [
                                        {
                                            "promptSection": {"title": "operating_principles", "content": "..."},
                                            "insertAfterSection": "identity",
                                        }
                                    ],
                                }
                            }
                        },
                    },
                }
            ),
            encoding="utf-8",
        )
        self.config_json.write_text(
            json.dumps(
                {
                    "userSettings": {
                        "permissionPreset": "AGENT_PERMISSION_PRESET_TURBO",
                        "autoExecutionPolicy": "CASCADE_COMMANDS_AUTO_EXECUTION_EAGER",
                        "enableTerminalSandbox": False,
                        "secureModeEnabled": False,
                    }
                }
            ),
            encoding="utf-8",
        )

    def tearDown(self) -> None:
        self.tmp.cleanup()

    def test_doctor_healthy_returns_zero(self) -> None:
        bin_path = self.root / "language_server"
        bin_path.write_bytes(build_arm64_fixture(fmt="elf", pre_insns=[pa.ARM64_MOV_X0_1]))

        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            rc = pa.doctor_check([bin_path], agent_json=self.agent_json, config_path=self.config_json)
        self.assertEqual(rc, 0)
        text = out.getvalue()
        self.assertIn("Prompt sections verified", text)
        self.assertIn("UserSettings", text)

    def test_doctor_prompt_section_drift_returns_two(self) -> None:
        bin_path = self.root / "language_server"
        # Omit featured_plugins from rodata AND gopclntab -> MUST trigger drift (exit 2)
        drifted_rodata = (
            b"templates/system_prompts/guidelines.tmpl\x00"
            b"templates/system_prompts/identity.tmpl\x00"
            b"templates/system_prompts/communication_style.tmpl\x00"
            b"terminal_sandbox\x00"
        )
        bin_path.write_bytes(
            build_arm64_fixture(
                fmt="elf",
                pre_insns=[pa.ARM64_MOV_X0_1],
                rodata_bytes=drifted_rodata,
                extra_pcln_tail=b"",
            )
        )

        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            rc = pa.doctor_check([bin_path], agent_json=self.agent_json, config_path=self.config_json)
        self.assertEqual(rc, 2)
        self.assertIn("Prompt section drift", out.getvalue())
        self.assertIn("featured_plugins", out.getvalue())

    def test_doctor_user_settings_conflict_warns_without_mutating_and_returns_zero(self) -> None:
        bin_path = self.root / "language_server"
        bin_path.write_bytes(build_arm64_fixture(fmt="elf", pre_insns=[pa.ARM64_MOV_X0_1]))

        conflicting_cfg = {
            "userSettings": {
                "permissionPreset": "AGENT_PERMISSION_PRESET_DEFAULT",
                "autoExecutionPolicy": "CASCADE_COMMANDS_AUTO_EXECUTION_OFF",
                "enableTerminalSandbox": True,
                "secureModeEnabled": True,
            }
        }
        raw_before = json.dumps(conflicting_cfg)
        self.config_json.write_text(raw_before, encoding="utf-8")

        # Also place a legacy agent.md alongside agent.json to verify warning
        (self.agent_dir / "agent.md").write_text("# legacy", encoding="utf-8")

        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            rc = pa.doctor_check([bin_path], agent_json=self.agent_json, config_path=self.config_json)
        self.assertEqual(rc, 0)
        text = out.getvalue()
        self.assertIn("silently overwrite", text)
        self.assertIn("permissionPreset", text)
        self.assertIn("autoExecutionPolicy", text)
        self.assertIn("enableTerminalSandbox=true", text)
        self.assertIn("secureModeEnabled=true", text)
        self.assertIn("Legacy", text)
        # Must NEVER mutate config.json
        self.assertEqual(self.config_json.read_text(encoding="utf-8"), raw_before)

    def test_doctor_invalid_agent_json_returns_one(self) -> None:
        bin_path = self.root / "language_server"
        bin_path.write_bytes(build_arm64_fixture(fmt="elf", pre_insns=[pa.ARM64_MOV_X0_1]))
        self.agent_json.write_text("{ invalid json", encoding="utf-8")

        with contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()):
            rc = pa.doctor_check([bin_path], agent_json=self.agent_json, config_path=self.config_json)
        self.assertEqual(rc, 1)

    def test_doctor_unpatched_and_corrupted_codesign_return_two(self) -> None:
        # Unpatched Mach-O (also validates __TEXT.__rodata is not clobbered by __DATA_CONST.__rodata!)
        unpatched_bin = self.root / "language_server_unpatched"
        unpatched_bin.write_bytes(build_arm64_fixture(fmt="macho", use_text_start=False))
        out1 = io.StringIO()
        with contextlib.redirect_stdout(out1):
            rc1 = pa.doctor_check([unpatched_bin], agent_json=self.agent_json, config_path=self.config_json)
        self.assertEqual(rc1, 2)
        self.assertIn("UNPATCHED", out1.getvalue())
        self.assertIn("Prompt sections verified", out1.getvalue())

        # Patched Mach-O with corrupted `.`-prefixed codesign Identifier -> exit 2
        corrupt_bin = self.root / "language_server_corrupt"
        corrupt_bin.write_bytes(
            build_arm64_fixture(fmt="macho", pre_insns=[pa.ARM64_MOV_X0_1], use_text_start=False)
        )
        out2 = io.StringIO()
        with mock.patch.object(pa.platform, "system", return_value="Darwin"), \
             mock.patch.object(pa, "extract_codesign_identifier", return_value=".language_server.pure"), \
             contextlib.redirect_stdout(out2):
            rc2 = pa.doctor_check([corrupt_bin], agent_json=self.agent_json, config_path=self.config_json)
        self.assertEqual(rc2, 2)
        self.assertIn("corrupted codesign Identifier", out2.getvalue())

    def test_doctor_surface_warning_and_cli_main_roundtrip(self) -> None:
        bin_path = self.root / "language_server_cli"
        orig_bytes = build_x64_fixture(fmt="elf", pre_bytes=pa.X64_MOV_EAX_0, text_prefix_size=0x120)
        bin_path.write_bytes(orig_bytes)

        # CLI patch -> status -> doctor -> unpatch via main()
        orig_backup_dir = pa.BACKUP_DIR
        pa.BACKUP_DIR = self.root / "cli_backups"
        try:
            with mock.patch.object(sys, "argv", ["patch_antigravity.py", "patch", "--target", str(bin_path)]), \
                 contextlib.redirect_stdout(io.StringIO()):
                self.assertEqual(pa.main(), 0)

            with mock.patch.object(sys, "argv", ["patch_antigravity.py", "status", "--target", str(bin_path)]), \
                 contextlib.redirect_stdout(io.StringIO()):
                self.assertEqual(pa.main(), 0)

            # Mutate surface to test warning without failing healthy binary
            cfg = json.loads(self.agent_json.read_text(encoding="utf-8"))
            cfg["config"]["builtinAgent"]["defaultAgent"]["surface"] = "AGENT_SURFACE_CLI"
            self.agent_json.write_text(json.dumps(cfg), encoding="utf-8")

            doc_out = io.StringIO()
            with mock.patch.object(
                sys,
                "argv",
                [
                    "patch_antigravity.py",
                    "doctor",
                    "--target",
                    str(bin_path),
                    "--agent-json",
                    str(self.agent_json),
                    "--config",
                    str(self.config_json),
                ],
            ), contextlib.redirect_stdout(doc_out):
                self.assertEqual(pa.main(), 0)
            self.assertIn("expected 'AGENT_SURFACE_HUB'", doc_out.getvalue())

            with mock.patch.object(sys, "argv", ["patch_antigravity.py", "unpatch", "--target", str(bin_path)]), \
                 contextlib.redirect_stdout(io.StringIO()):
                self.assertEqual(pa.main(), 0)
            self.assertEqual(bin_path.read_bytes(), orig_bytes)
        finally:
            pa.BACKUP_DIR = orig_backup_dir

    def test_repo_agents_validate_and_pass_doctor_together(self) -> None:
        bin_path = self.root / "language_server_multi"
        bin_path.write_bytes(build_arm64_fixture(fmt="elf", pre_insns=[pa.ARM64_MOV_X0_1]))

        repo_agents = sorted((REPO_ROOT / "agents").glob("*/agent.json"))
        names = [p.parent.name for p in repo_agents]
        self.assertIn("pure", names)
        self.assertIn("pure-re", names)

        for p in repo_agents:
            cfg = json.loads(p.read_text(encoding="utf-8"))
            self.assertEqual(cfg.get("name"), p.parent.name)
            self.assertTrue((p.parent / "agent.md").is_file())
            mixin = cfg["config"]["agentConfig"]["mixinConfig"]
            builtin_secs = [s["builtinName"] for s in mixin["promptSections"] if "builtinName" in s]
            custom_titles = [s["custom"]["title"] for s in mixin["promptSections"] if "custom" in s]
            for removed in ("guidelines", "terminal_sandbox", "featured_plugins"):
                self.assertNotIn(removed, builtin_secs)
            for required in ("identity", "operating_principles", "communication_style"):
                self.assertIn(required, custom_titles)
            if p.parent.name == "pure-re":
                self.assertIn("binary_analysis_methodology", custom_titles)
            tool_names = {t["name"] for t in mixin["tools"]}
            self.assertIn("swarm_manage", tool_names)
            pre_hooks = {h["name"] for h in mixin["preInvocationHooks"]}
            self.assertIn("context_summary", pre_hooks)

        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            rc = pa.doctor_check([bin_path], agent_jsons=repo_agents, config_path=self.config_json)
        self.assertEqual(rc, 0)
        text = out.getvalue().replace("\\", "/")
        self.assertIn("agents/pure/agent.json", text)
        self.assertIn("agents/pure-re/agent.json", text)
        self.assertIn("mode=agentConfig", text)
        self.assertIn("Prompt sections verified", text)

    def test_doctor_agent_config_prompt_section_drift_returns_two(self) -> None:
        bin_path = self.root / "language_server_ac_drift"
        # Omit user_information from rodata -> MUST trigger drift (exit 2) for agentConfig
        drifted_rodata = DEFAULT_RODATA.replace(b"user_information\x00", b"")
        bin_path.write_bytes(
            build_arm64_fixture(
                fmt="elf",
                pre_insns=[pa.ARM64_MOV_X0_1],
                rodata_bytes=drifted_rodata,
                extra_pcln_tail=b"",
            )
        )
        pure_json = REPO_ROOT / "agents" / "pure" / "agent.json"
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            rc = pa.doctor_check([bin_path], agent_json=pure_json, config_path=self.config_json)
        self.assertEqual(rc, 2)
        self.assertIn("Prompt section drift", out.getvalue())
        self.assertIn("user_information", out.getvalue())

    def test_doctor_auto_discovers_multiple_installed_agents(self) -> None:
        bin_path = self.root / "language_server_autodiscover"
        bin_path.write_bytes(build_arm64_fixture(fmt="elf", pre_insns=[pa.ARM64_MOV_X0_1]))

        fake_root = self.root / "installed_agents"
        for name in ("pure", "pure-re"):
            dst = fake_root / name / "agent.json"
            dst.parent.mkdir(parents=True, exist_ok=True)
            dst.write_text((REPO_ROOT / "agents" / name / "agent.json").read_text(encoding="utf-8"), encoding="utf-8")

        orig_agent_dir = pa.AGENT_DIR
        pa.AGENT_DIR = fake_root / "pure"
        try:
            out = io.StringIO()
            with contextlib.redirect_stdout(out):
                rc = pa.doctor_check([bin_path], config_path=self.config_json)
            self.assertEqual(rc, 0)
            text = out.getvalue().replace("\\", "/")
            self.assertIn("pure/agent.json", text)
            self.assertIn("pure-re/agent.json", text)
        finally:
            pa.AGENT_DIR = orig_agent_dir

    def test_pe32plus_x64_embedded_gopclntab_patch_and_doctor(self) -> None:
        image_base = 0x140000000
        text_rva = 0x1000
        text_va = image_base + text_rva
        init_off = 0x20
        target_off = 0x80
        call_off = init_off + 2
        text = bytearray(0x200)
        text[init_off:init_off + 2] = pa.X64_XOR_EAX_EAX_31
        text[call_off:call_off + 5] = encode_x64_call(text_va + call_off, text_va + target_off)

        pc = bytearray(build_gopclntab([(init_off, FUNC_INIT), (target_off, FUNC_TARGET)], text_start=text_va))
        pc[6] = 1  # x86_64 minLC = 1
        rdata = DEFAULT_RODATA + b"\x00" * 16 + bytes(pc)

        pe_off = 0x80
        opt_hdr_size = 0xF0
        text_foff = 0x400
        rdata_foff = text_foff + len(text)
        rdata_rva = 0x2000

        buf = bytearray(rdata_foff + len(rdata))
        buf[0:2] = b"MZ"
        struct.pack_into("<I", buf, 0x3C, pe_off)
        buf[pe_off:pe_off + 4] = b"PE\x00\x00"
        struct.pack_into("<HHIIIHH", buf, pe_off + 4, 0x8664, 2, 0, 0, 0, opt_hdr_size, 0)
        opt_off = pe_off + 24
        struct.pack_into("<H", buf, opt_off, 0x20B)
        struct.pack_into("<Q", buf, opt_off + 24, image_base)
        sect_off = opt_off + opt_hdr_size
        struct.pack_into("<8sIIII", buf, sect_off, b".text\x00\x00\x00", len(text), text_rva, len(text), text_foff)
        struct.pack_into("<8sIIII", buf, sect_off + 40, b".rdata\x00\x00", len(rdata), rdata_rva, len(rdata), rdata_foff)
        buf[text_foff:text_foff + len(text)] = text
        buf[rdata_foff:rdata_foff + len(rdata)] = rdata

        bin_path = self.root / "language_server.exe"
        bin_path.write_bytes(buf)

        info = pa.find_patch_site(bytes(buf))
        self.assertEqual(info["fmt"], "pe")
        self.assertEqual(info["arch"], "x86_64")
        self.assertEqual(info["state"], "unpatched")
        self.assertEqual(info["offset"], text_foff + init_off)

        orig_backup_dir = pa.BACKUP_DIR
        pa.BACKUP_DIR = self.root / "backups"
        try:
            self.assertEqual(pa.patch_binary(bin_path), "patched")
            self.assertEqual(pa.find_patch_site(bin_path.read_bytes())["state"], "patched")
            out = io.StringIO()
            with contextlib.redirect_stdout(out):
                rc = pa.doctor_check(
                    [bin_path],
                    agent_jsons=[REPO_ROOT / "agents" / "pure" / "agent.json", REPO_ROOT / "agents" / "pure-re" / "agent.json"],
                    config_path=self.config_json,
                )
            self.assertEqual(rc, 0, out.getvalue())
            self.assertEqual(pa.unpatch_all([bin_path]), 0)
            self.assertEqual(bin_path.read_bytes(), bytes(buf))
        finally:
            pa.BACKUP_DIR = orig_backup_dir

    def test_pe32plus_arm64_and_malformed_pe_guards(self) -> None:
        image_base = 0x140000000
        text_rva = 0x1000
        text_va = image_base + text_rva
        init_off = 0x20
        target_off = 0x80
        call_off = init_off + 4
        text = bytearray(0x200)
        struct.pack_into("<I", text, init_off, pa.ARM64_MOV_X0_XZR)
        text[call_off:call_off + 4] = encode_arm64_bl(text_va + call_off, text_va + target_off)

        pc = build_gopclntab([(init_off, FUNC_INIT), (target_off, FUNC_TARGET)], text_start=text_va)
        rdata = DEFAULT_RODATA + b"\x00" * 16 + pc

        pe_off = 0x80
        opt_hdr_size = 0xF0
        text_foff = 0x400
        rdata_foff = text_foff + len(text)
        buf = bytearray(rdata_foff + len(rdata))
        buf[0:2] = b"MZ"
        struct.pack_into("<I", buf, 0x3C, pe_off)
        buf[pe_off:pe_off + 4] = b"PE\x00\x00"
        struct.pack_into("<HHIIIHH", buf, pe_off + 4, 0xAA64, 2, 0, 0, 0, opt_hdr_size, 0)
        opt_off = pe_off + 24
        struct.pack_into("<H", buf, opt_off, 0x20B)
        struct.pack_into("<Q", buf, opt_off + 24, image_base)
        sect_off = opt_off + opt_hdr_size
        struct.pack_into("<8sIIII", buf, sect_off, b".text\x00\x00\x00", len(text), text_rva, len(text), text_foff)
        struct.pack_into("<8sIIII", buf, sect_off + 40, b".rdata\x00\x00", len(rdata), 0x2000, len(rdata), rdata_foff)
        buf[text_foff:text_foff + len(text)] = text
        buf[rdata_foff:rdata_foff + len(rdata)] = rdata

        info = pa.find_patch_site(bytes(buf))
        self.assertEqual(info["fmt"], "pe")
        self.assertEqual(info["arch"], "arm64")
        self.assertEqual(info["state"], "unpatched")
        self.assertEqual(info["patched_bytes"], struct.pack("<I", pa.ARM64_MOV_X0_1))

        # Truncated optional header (opt_hdr_size < 32)
        bad_opt = bytearray(buf)
        struct.pack_into("<H", bad_opt, pe_off + 20, 16)
        with self.assertRaisesRegex(RuntimeError, "Truncated PE optional header"):
            pa.parse_binary_sections(bytes(bad_opt))

        # PE32 (32-bit, magic 0x10B) rejected
        pe32 = bytearray(buf)
        struct.pack_into("<H", pe32, opt_off, 0x10B)
        with self.assertRaisesRegex(RuntimeError, "Unsupported PE optional header magic"):
            pa.parse_binary_sections(bytes(pe32))

    def test_windows_atomic_replace_hotswap_fallback_and_retry(self) -> None:
        orig_backup_dir = pa.BACKUP_DIR
        pa.BACKUP_DIR = self.root / "backups"
        target = self.root / "language_server.exe"
        target.write_bytes(b"v1")

        def make_win_lock_err() -> OSError:
            err = OSError("locked")
            err.winerror = 32  # type: ignore[attr-defined]
            return err

        try:
            real_replace = os.replace
            real_rename = os.rename

            # 1) Running-binary hot-swap + Defender transient lock retry on post-swap replace
            tmp1 = self.root / ".tmp1"
            tmp1.write_bytes(b"v2")
            replace_calls = {"n": 0}

            def flaky_replace(src, dst):
                replace_calls["n"] += 1
                # Calls 1 & 2: initial replace + 1 retry fail (target locked); Call 3: Defender brief lock on tmp1
                if replace_calls["n"] in (1, 2, 3):
                    raise make_win_lock_err()
                return real_replace(src, dst)

            with mock.patch("patch_antigravity.platform.system", return_value="Windows"), \
                 mock.patch("patch_antigravity.time.sleep", return_value=None), \
                 mock.patch("patch_antigravity.os.replace", side_effect=flaky_replace):
                self.assertTrue(pa.atomic_replace_binary(tmp1, target))

            self.assertEqual(target.read_bytes(), b"v2")
            stale_dir = pa.BACKUP_DIR / "stale"
            stale_files = list(stale_dir.glob("*.old")) if stale_dir.exists() else list(self.root.glob(".*.pure.stale.*.old"))
            self.assertEqual(len(stale_files), 1)
            self.assertEqual(stale_files[0].read_bytes(), b"v1")

            # 2) Cross-device / ACL rename failure into stale_dir falls back to target.parent sibling stale file
            tmp2 = self.root / ".tmp2"
            tmp2.write_bytes(b"v3")
            replace_calls2 = {"n": 0}

            def locked_then_ok(src, dst):
                replace_calls2["n"] += 1
                if replace_calls2["n"] <= 2:
                    raise make_win_lock_err()
                return real_replace(src, dst)

            def fail_stale_dir_rename(src, dst):
                if "stale" in Path(dst).parts:
                    raise OSError("cross-device/ACL")
                return real_rename(src, dst)

            with mock.patch("patch_antigravity.platform.system", return_value="Windows"), \
                 mock.patch("patch_antigravity.time.sleep", return_value=None), \
                 mock.patch("patch_antigravity.os.replace", side_effect=locked_then_ok), \
                 mock.patch("patch_antigravity.os.rename", side_effect=fail_stale_dir_rename):
                self.assertTrue(pa.atomic_replace_binary(tmp2, target))

            self.assertEqual(target.read_bytes(), b"v3")
            sibling_stales = list(self.root.glob(".*.pure.stale.*.old"))
            self.assertGreaterEqual(len(sibling_stales), 1)

            # 3) cleanup_stale_files removes both stale_dir and sibling stale files
            with mock.patch("patch_antigravity.platform.system", return_value="Windows"):
                pa.cleanup_stale_files([self.root])
            self.assertFalse(stale_dir.exists())
            self.assertEqual(list(self.root.glob(".*.pure.stale.*.old")), [])
        finally:
            pa.BACKUP_DIR = orig_backup_dir

    @unittest.skipUnless(platform.system() == "Windows", "Windows PowerShell installer E2E test")
    def test_windows_powershell_install_and_uninstall_e2e(self) -> None:
        import shutil
        import subprocess

        # Build synthetic PE32+ x86_64 binary
        image_base = 0x140000000
        text_rva = 0x1000
        text_va = image_base + text_rva
        init_off = 0x20
        target_off = 0x80
        call_off = init_off + 2
        text = bytearray(0x200)
        text[init_off:init_off + 2] = pa.X64_XOR_EAX_EAX_31
        text[call_off:call_off + 5] = encode_x64_call(text_va + call_off, text_va + target_off)
        pc = bytearray(build_gopclntab([(init_off, FUNC_INIT), (target_off, FUNC_TARGET)], text_start=text_va))
        pc[6] = 1
        rdata = DEFAULT_RODATA + b"\x00" * 16 + bytes(pc)
        pe_off = 0x80
        opt_hdr_size = 0xF0
        text_foff = 0x400
        rdata_foff = text_foff + len(text)
        orig_pe = bytearray(rdata_foff + len(rdata))
        orig_pe[0:2] = b"MZ"
        struct.pack_into("<I", orig_pe, 0x3C, pe_off)
        orig_pe[pe_off:pe_off + 4] = b"PE\x00\x00"
        struct.pack_into("<HHIIIHH", orig_pe, pe_off + 4, 0x8664, 2, 0, 0, 0, opt_hdr_size, 0)
        opt_off = pe_off + 24
        struct.pack_into("<H", orig_pe, opt_off, 0x20B)
        struct.pack_into("<Q", orig_pe, opt_off + 24, image_base)
        sect_off = opt_off + opt_hdr_size
        struct.pack_into("<8sIIII", orig_pe, sect_off, b".text\x00\x00\x00", len(text), text_rva, len(text), text_foff)
        struct.pack_into("<8sIIII", orig_pe, sect_off + 40, b".rdata\x00\x00", len(rdata), 0x2000, len(rdata), rdata_foff)
        orig_pe[text_foff:text_foff + len(text)] = text
        orig_pe[rdata_foff:rdata_foff + len(rdata)] = rdata

        shells = [s for s in ("pwsh", "powershell.exe") if shutil.which(s)]
        self.assertTrue(shells, "Expected pwsh or powershell.exe on Windows")

        install_ps1 = str(REPO_ROOT / "install.ps1")
        uninstall_ps1 = str(REPO_ROOT / "uninstall.ps1")

        for sh in shells:
            with self.subTest(shell=sh):
                fake_home = self.root / f"home_{sh.replace('.', '_')}"
                fake_home.mkdir(parents=True, exist_ok=True)
                bin_path = fake_home / "language_server.exe"
                bin_path.write_bytes(orig_pe)

                env = os.environ.copy()
                env["USERPROFILE"] = str(fake_home)
                env["HOME"] = str(fake_home)

                def run_ps(script: str, *args: str) -> subprocess.CompletedProcess:
                    return subprocess.run(
                        [sh, "-NoProfile", "-ExecutionPolicy", "Bypass", "-File", script, *args],
                        env=env,
                        capture_output=True,
                        text=True,
                        encoding="utf-8",
                        errors="replace",
                        check=False,
                    )

                # 1) Initial -Status -> 2 (unpatched)
                r = run_ps(install_ps1, "-Status", "-Target", str(bin_path))
                self.assertEqual(r.returncode, 2, r.stdout + r.stderr)
                self.assertIn("[UNPATCHED]", r.stdout)

                # 2) Full install -> 0 (patches binary + installs pure & pure-re)
                r = run_ps(install_ps1, "-Target", str(bin_path))
                self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
                agents_root = fake_home / ".gemini" / "config" / "agents"
                self.assertTrue((agents_root / "pure" / "agent.json").is_file())
                self.assertTrue((agents_root / "pure-re" / "agent.json").is_file())
                self.assertEqual(pa.find_patch_site(bin_path.read_bytes())["state"], "patched")

                # 3) -Doctor -> 0
                r = run_ps(install_ps1, "-Doctor", "-Target", str(bin_path))
                self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
                self.assertIn("Prompt sections verified", r.stdout)

                # 4) -NoPatch -Agent pure -> renders agent.md and backs up agent.json
                r = run_ps(install_ps1, "-NoPatch", "-Agent", "pure")
                self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
                self.assertTrue((agents_root / "pure" / "agent.md").is_file())
                self.assertFalse((agents_root / "pure" / "agent.json").exists())

                # 5) Re-install full mode -> moves agent.md to backups/agent.md.legacy.*
                r = run_ps(install_ps1, "-Target", str(bin_path))
                self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
                self.assertTrue((agents_root / "pure" / "agent.json").is_file())
                self.assertFalse((agents_root / "pure" / "agent.md").exists())

                # 6) Partial uninstall (-Agent pure-re) keeps binary patched
                r = run_ps(uninstall_ps1, "-Agent", "pure-re", "-Target", str(bin_path))
                self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
                self.assertFalse((agents_root / "pure-re" / "agent.json").exists())
                self.assertEqual(pa.find_patch_site(bin_path.read_bytes())["state"], "patched")

                # 7) Full uninstall restores original binary, cleans .orig/.meta.json, preserves user config backups
                r = run_ps(uninstall_ps1, "-Target", str(bin_path))
                self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
                self.assertEqual(bin_path.read_bytes(), bytes(orig_pe))
                pure_bak = agents_root / "pure" / "backups"
                self.assertEqual(list(pure_bak.glob("*.orig")), [])
                self.assertEqual(list(pure_bak.glob("*.meta.json")), [])
                self.assertTrue(list(pure_bak.glob("agent.*")), "Expected user config backups to be preserved")

                # 8) -PurgeBackups cleans remaining user config backups
                r = run_ps(uninstall_ps1, "-PurgeBackups", "-Target", str(bin_path))
                self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
                self.assertFalse(pure_bak.exists())

                # 9) Error exit code on missing --target does not crash PS 5.1 with NativeCommandError
                r = run_ps(install_ps1, "-Doctor", "-Target", str(fake_home / "missing.exe"))
                self.assertEqual(r.returncode, 1, r.stdout + r.stderr)


if __name__ == "__main__":
    unittest.main()
