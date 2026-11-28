#!/usr/bin/env python3
"""Generate a deterministic 2 MiB (4096 * 512) Protective-MBR + GPT + FAT32 disk image."""

import os
import struct
import sys
import zlib

SECTOR_SIZE = 512
TOTAL_SECTORS = 4096

# GPT layout
GPT_HEADER_LBA = 1
GPT_BACKUP_LBA = TOTAL_SECTORS - 1  # 4095
GPT_FIRST_USABLE_LBA = 34
GPT_LAST_USABLE_LBA = 4062
GPT_PART_ENTRY_LBA = 2
GPT_NUM_PART_ENTRIES = 128
GPT_PART_ENTRY_SIZE = 128
GPT_PART_ARRAY_BYTES = GPT_NUM_PART_ENTRIES * GPT_PART_ENTRY_SIZE  # 16384 (32 sectors)

# Partition 0: FAT32 volume
PART0_FIRST_LBA = 64
PART0_LAST_LBA = 4000
PART0_TOTAL_SECTORS = PART0_LAST_LBA - PART0_FIRST_LBA + 1  # 3937

# FAT32 parameters
FAT_RESERVED_SECTORS = 32
FAT_NUM_FATS = 2
FAT_SIZE_32 = 32
FAT_ROOT_CLUSTER = 2
FAT_FSINFO_SECTOR = 1
FAT_BACKUP_BOOT = 6

# Fixed deterministic GUIDs (mixed-endian Microsoft/GPT binary layout)
# Disk GUID: 12345678-9ABC-DEF0-1122-334455667788
DISK_GUID = struct.pack(
    "<IHH8B",
    0x12345678,
    0x9ABC,
    0xDEF0,
    0x11, 0x22, 0x33, 0x44, 0x55, 0x66, 0x77, 0x88,
)
# Basic Data GUID: EBD0A0A2-B9E5-4433-87C0-68B6B72699C7
BASIC_DATA_GUID = struct.pack(
    "<IHH8B",
    0xEBD0A0A2,
    0xB9E5,
    0x4433,
    0x87, 0xC0, 0x68, 0xB6, 0xB7, 0x26, 0x99, 0xC7,
)
# Partition 0 Unique GUID: A1B2C3D4-E5F6-4789-90AB-CDEF01234567
PART0_UNIQUE_GUID = struct.pack(
    "<IHH8B",
    0xA1B2C3D4,
    0xE5F6,
    0x4789,
    0x90, 0xAB, 0xCD, 0xEF, 0x01, 0x23, 0x45, 0x67,
)

FILE_NAME_8_3 = b"HELLO   TXT"
FILE_PAYLOAD = (
    b"XU-OS-NVME-FAT32-OK\n"
    + (b"A" * (600 - 20 - 17))
    + b"CLUSTER2-TAIL-OK\n"
)
assert len(FILE_PAYLOAD) == 600


def build_protective_mbr() -> bytes:
    mbr = bytearray(SECTOR_SIZE)
    # Partition entry 0 at offset 446: Protective MBR entry covering LBA 1..4095
    struct.pack_into(
        "<B3sB3sII",
        mbr,
        446,
        0x00,               # boot indicator
        b"\x00\x02\x00",    # starting CHS
        0xEE,               # protective GPT type
        b"\xFF\xFF\xFF",    # ending CHS
        1,                  # starting LBA
        TOTAL_SECTORS - 1,  # sector count (4095)
    )
    struct.pack_into("<H", mbr, 510, 0xAA55)
    return bytes(mbr)


def build_gpt_tables() -> tuple[bytes, bytes]:
    part_array = bytearray(GPT_PART_ARRAY_BYTES)
    part_name = "XUOS-FAT32".encode("utf-16-le")
    part_name_padded = part_name + b"\x00" * (72 - len(part_name))

    struct.pack_into(
        "<16s16sQQQ72s",
        part_array,
        0,
        BASIC_DATA_GUID,
        PART0_UNIQUE_GUID,
        PART0_FIRST_LBA,
        PART0_LAST_LBA,
        0,
        part_name_padded,
    )

    part_array_crc32 = zlib.crc32(part_array) & 0xFFFFFFFF

    gpt_hdr = bytearray(SECTOR_SIZE)
    struct.pack_into(
        "<8sIIIIQQQQ16sQIII",
        gpt_hdr,
        0,
        b"EFI PART",
        0x00010000,
        92,
        0,  # header_crc32 placeholder
        0,  # reserved
        GPT_HEADER_LBA,
        GPT_BACKUP_LBA,
        GPT_FIRST_USABLE_LBA,
        GPT_LAST_USABLE_LBA,
        DISK_GUID,
        GPT_PART_ENTRY_LBA,
        GPT_NUM_PART_ENTRIES,
        GPT_PART_ENTRY_SIZE,
        part_array_crc32,
    )
    header_crc32 = zlib.crc32(gpt_hdr[:92]) & 0xFFFFFFFF
    struct.pack_into("<I", gpt_hdr, 16, header_crc32)
    return bytes(gpt_hdr), bytes(part_array)


def build_fat32_boot_and_fsinfo() -> tuple[bytes, bytes]:
    vbr = bytearray(SECTOR_SIZE)
    vbr[0:3] = b"\xEB\x58\x90"
    vbr[3:11] = b"XUOSFAT3"
    struct.pack_into(
        "<HBHBHHBHHHII",
        vbr,
        11,
        SECTOR_SIZE,          # 11: bytes_per_sector = 512
        1,                    # 13: sectors_per_cluster = 1
        FAT_RESERVED_SECTORS, # 14: reserved_sectors = 32
        FAT_NUM_FATS,         # 16: num_fats = 2
        0,                    # 17: root_entry_count = 0
        0,                    # 19: total_sectors_16 = 0
        0xF8,                 # 21: media = 0xF8
        0,                    # 22: fat_size_16 = 0
        63,                   # 24: sectors_per_track = 63
        255,                  # 26: num_heads = 255
        PART0_FIRST_LBA,      # 28: hidden_sectors = 64
        PART0_TOTAL_SECTORS,  # 32: total_sectors_32 = 3937
    )
    struct.pack_into(
        "<IHHIHH12sBBBI11s8s",
        vbr,
        36,
        FAT_SIZE_32,          # 36: fat_size_32 = 32
        0,                    # 40: ext_flags = 0
        0,                    # 42: fs_version = 0
        FAT_ROOT_CLUSTER,     # 44: root_cluster = 2
        FAT_FSINFO_SECTOR,    # 48: fs_info = 1
        FAT_BACKUP_BOOT,      # 50: backup_boot = 6
        b"\x00" * 12,         # 52: reserved
        0x80,                 # 64: drive_number
        0,                    # 65: reserved1
        0x29,                 # 66: boot_signature
        0x20261128,           # 67: volume_id
        b"XUOS-FAT32 ",       # 71: volume_label
        b"FAT32   ",          # 82: fs_type
    )
    struct.pack_into("<H", vbr, 510, 0xAA55)

    fsinfo = bytearray(SECTOR_SIZE)
    struct.pack_into("<I", fsinfo, 0, 0x41615252)
    struct.pack_into("<I", fsinfo, 484, 0x61417272)
    data_clusters = PART0_TOTAL_SECTORS - FAT_RESERVED_SECTORS - (FAT_NUM_FATS * FAT_SIZE_32)
    struct.pack_into("<II", fsinfo, 488, data_clusters - 3, 5)
    struct.pack_into("<H", fsinfo, 510, 0xAA55)
    return bytes(vbr), bytes(fsinfo)


def build_image(out_path: str) -> None:
    img = bytearray(TOTAL_SECTORS * SECTOR_SIZE)

    # LBA 0: Protective MBR
    img[0:SECTOR_SIZE] = build_protective_mbr()

    # LBA 1: GPT Header, LBA 2..33: GPT Partition Array
    gpt_hdr, part_array = build_gpt_tables()
    img[GPT_HEADER_LBA * SECTOR_SIZE : (GPT_HEADER_LBA + 1) * SECTOR_SIZE] = gpt_hdr
    part_start = GPT_PART_ENTRY_LBA * SECTOR_SIZE
    img[part_start : part_start + len(part_array)] = part_array

    # LBA 64: FAT32 Boot Sector, LBA 65: FSInfo, LBA 70/71: Backup Boot/FSInfo
    vbr, fsinfo = build_fat32_boot_and_fsinfo()
    vbr_off = PART0_FIRST_LBA * SECTOR_SIZE
    img[vbr_off : vbr_off + SECTOR_SIZE] = vbr
    fsi_off = (PART0_FIRST_LBA + FAT_FSINFO_SECTOR) * SECTOR_SIZE
    img[fsi_off : fsi_off + SECTOR_SIZE] = fsinfo
    bk_vbr_off = (PART0_FIRST_LBA + FAT_BACKUP_BOOT) * SECTOR_SIZE
    img[bk_vbr_off : bk_vbr_off + SECTOR_SIZE] = vbr
    bk_fsi_off = (PART0_FIRST_LBA + FAT_BACKUP_BOOT + FAT_FSINFO_SECTOR) * SECTOR_SIZE
    img[bk_fsi_off : bk_fsi_off + SECTOR_SIZE] = fsinfo

    # FAT1 (LBA 96..127) and FAT2 (LBA 128..159)
    fat_start_lba = PART0_FIRST_LBA + FAT_RESERVED_SECTORS  # 96
    fat_table = bytearray(FAT_SIZE_32 * SECTOR_SIZE)
    struct.pack_into(
        "<IIIII",
        fat_table,
        0,
        0x0FFFFFF8,  # entry 0: media type
        0x0FFFFFFF,  # entry 1: EOC
        0x0FFFFFFF,  # entry 2: root directory EOC
        4,           # entry 3: HELLO.TXT cluster 3 -> cluster 4
        0x0FFFFFFF,  # entry 4: HELLO.TXT cluster 4 EOC
    )
    fat1_off = fat_start_lba * SECTOR_SIZE
    fat2_off = (fat_start_lba + FAT_SIZE_32) * SECTOR_SIZE
    img[fat1_off : fat1_off + len(fat_table)] = fat_table
    img[fat2_off : fat2_off + len(fat_table)] = fat_table

    # Data area starts at LBA 160 (Cluster 2)
    data_start_lba = fat_start_lba + FAT_NUM_FATS * FAT_SIZE_32  # 160

    # Cluster 2 (LBA 160): Root directory entry 0 = HELLO.TXT (cluster 3, size 600)
    root_dir_off = data_start_lba * SECTOR_SIZE
    struct.pack_into(
        "<11sBBBHHHHHHHI",
        img,
        root_dir_off,
        FILE_NAME_8_3,  # 0..11
        0x20,           # 11: attr = archive
        0,              # 12: nt_res
        0,              # 13: crt_time_tenth
        0,              # 14: crt_time
        0,              # 16: crt_date
        0,              # 18: lst_acc_date
        0,              # 20: first_cluster_hi
        0,              # 22: wrt_time
        0,              # 24: wrt_date
        3,              # 26: first_cluster_lo
        len(FILE_PAYLOAD),  # 28: file_size = 600
    )

    # Cluster 3 (LBA 161): first 512 bytes of HELLO.TXT
    c3_off = (data_start_lba + 1) * SECTOR_SIZE
    img[c3_off : c3_off + SECTOR_SIZE] = FILE_PAYLOAD[:SECTOR_SIZE]

    # Cluster 4 (LBA 162): remaining 88 bytes of HELLO.TXT
    c4_off = (data_start_lba + 2) * SECTOR_SIZE
    tail = FILE_PAYLOAD[SECTOR_SIZE:]
    img[c4_off : c4_off + len(tail)] = tail

    parent = os.path.dirname(os.path.abspath(out_path))
    if parent:
        os.makedirs(parent, exist_ok=True)
    with open(out_path, "wb") as f:
        f.write(img)


def main() -> int:
    if len(sys.argv) != 2:
        print(f"usage: {sys.argv[0]} <out_img>", file=sys.stderr)
        return 1
    build_image(sys.argv[1])
    return 0


if __name__ == "__main__":
    sys.exit(main())
