#!/usr/bin/env python3
"""Generate a deterministic 1 MiB (2048 * 512) ext2 filesystem image."""

import os
import struct
import sys

SECTOR_SIZE = 512
TOTAL_SECTORS = 2048
BLOCK_SIZE = 1024
TOTAL_BLOCKS = 1024
IMAGE_SIZE = TOTAL_BLOCKS * BLOCK_SIZE  # 1 MiB (2048 * 512 bytes)

EXT2_MAGIC = 0xEF53
EXT2_VALID_FS = 1
EXT2_ERRORS_CONTINUE = 1
EXT2_GOOD_OLD_REV = 0
EXT2_DYNAMIC_REV = 1
EXT2_FEATURE_INCOMPAT_FILETYPE = 0x0002

EXT2_INODES_COUNT = 128
EXT2_BLOCKS_PER_GROUP = 8192
EXT2_INODES_PER_GROUP = 128
EXT2_INODE_SIZE = 128
EXT2_FIRST_INO = 11

EXT2_FREE_BLOCKS = 1000
EXT2_FREE_INODES = 116

BLK_SUPERBLOCK = 1
BLK_GROUP_DESC = 2
BLK_BLOCK_BITMAP = 3
BLK_INODE_BITMAP = 4
BLK_INODE_TABLE = 5
BLK_ROOT_DIR = 21
BLK_HELLO_DATA = 22

INO_ROOT = 2
INO_HELLO = 12

EXT2_FT_REG_FILE = 1
EXT2_FT_DIR = 2

HELLO_NAME = b"hello.txt"
HELLO_PAYLOAD = b"XU-OS-AHCI-EXT2-DMA-OK!\n"
assert len(HELLO_PAYLOAD) == 24

FS_UUID = bytes.fromhex("58554f53455854320001020304050607")
VOLUME_NAME = b"XUOS-EXT2\x00"


def set_bitmap_range(buf: bytearray, base_off: int, count: int) -> None:
    """Set bits [0 .. count-1] in a bitmap starting at base_off."""
    for bit in range(count):
        buf[base_off + (bit // 8)] |= 1 << (bit % 8)


def write_inode(
    buf: bytearray,
    inode_num: int,
    mode: int,
    size: int,
    links_count: int,
    blocks_512: int,
    block0: int,
) -> None:
    """Write a 128-byte ext2 inode into the inode table (1-based inode_num)."""
    off = BLK_INODE_TABLE * BLOCK_SIZE + (inode_num - 1) * EXT2_INODE_SIZE
    struct.pack_into("<HHIIIIIHHIII", buf, off, mode, 0, size, 0, 0, 0, 0, 0, links_count, blocks_512, 0, 0)
    struct.pack_into("<I", buf, off + 40, block0)


def write_dir_entry(
    buf: bytearray,
    off: int,
    inode: int,
    rec_len: int,
    file_type: int,
    name: bytes,
) -> None:
    """Write an ext2 rev-1 directory entry at byte offset off."""
    struct.pack_into("<IHBB", buf, off, inode, rec_len, len(name), file_type)
    buf[off + 8 : off + 8 + len(name)] = name


def build_image(out_path: str) -> None:
    """Construct the deterministic 1 MiB ext2 image and write it to out_path."""
    img = bytearray(IMAGE_SIZE)

    # 1. Superblock at byte offset 1024 (Block 1)
    sb_off = BLK_SUPERBLOCK * BLOCK_SIZE
    struct.pack_into(
        "<13I6H4I2HI2H3I",
        img,
        sb_off,
        EXT2_INODES_COUNT,       # 0x00: s_inodes_count
        TOTAL_BLOCKS,            # 0x04: s_blocks_count
        0,                       # 0x08: s_r_blocks_count
        EXT2_FREE_BLOCKS,        # 0x0C: s_free_blocks_count
        EXT2_FREE_INODES,        # 0x10: s_free_inodes_count
        1,                       # 0x14: s_first_data_block
        0,                       # 0x18: s_log_block_size (1024B)
        0,                       # 0x1C: s_log_frag_size
        EXT2_BLOCKS_PER_GROUP,   # 0x20: s_blocks_per_group
        EXT2_BLOCKS_PER_GROUP,   # 0x24: s_frags_per_group
        EXT2_INODES_PER_GROUP,   # 0x28: s_inodes_per_group
        0,                       # 0x2C: s_mtime
        0,                       # 0x30: s_wtime
        0,                       # 0x34: s_mnt_count
        0xFFFF,                  # 0x36: s_max_mnt_count
        EXT2_MAGIC,              # 0x38: s_magic
        EXT2_VALID_FS,           # 0x3A: s_state
        EXT2_ERRORS_CONTINUE,    # 0x3C: s_errors
        0,                       # 0x3E: s_minor_rev_level
        0,                       # 0x40: s_lastcheck
        0,                       # 0x44: s_checkinterval
        0,                       # 0x48: s_creator_os (Linux)
        EXT2_DYNAMIC_REV,        # 0x4C: s_rev_level
        0,                       # 0x50: s_def_resuid
        0,                       # 0x52: s_def_resgid
        EXT2_FIRST_INO,          # 0x54: s_first_ino
        EXT2_INODE_SIZE,         # 0x58: s_inode_size
        0,                       # 0x5A: s_block_group_nr
        0,                       # 0x5C: s_feature_compat
        EXT2_FEATURE_INCOMPAT_FILETYPE,  # 0x60: s_feature_incompat
        0,                       # 0x64: s_feature_ro_compat
    )
    img[sb_off + 0x68 : sb_off + 0x78] = FS_UUID
    vol_padded = VOLUME_NAME.ljust(16, b"\x00")
    img[sb_off + 0x78 : sb_off + 0x88] = vol_padded

    # 2. Block Group Descriptor at byte offset 2048 (Block 2)
    bg_off = BLK_GROUP_DESC * BLOCK_SIZE
    struct.pack_into(
        "<IIIHHH",
        img,
        bg_off,
        BLK_BLOCK_BITMAP,        # 0x00: bg_block_bitmap
        BLK_INODE_BITMAP,        # 0x04: bg_inode_bitmap
        BLK_INODE_TABLE,         # 0x08: bg_inode_table
        EXT2_FREE_BLOCKS,        # 0x0C: bg_free_blocks_count
        EXT2_FREE_INODES,        # 0x0E: bg_free_inodes_count
        1,                       # 0x10: bg_used_dirs_count
    )

    # 3. Block Bitmap (Block 3): bits 0..22 set; Inode Bitmap (Block 4): bits 0..11 set
    set_bitmap_range(img, BLK_BLOCK_BITMAP * BLOCK_SIZE, 23)
    set_bitmap_range(img, BLK_INODE_BITMAP * BLOCK_SIZE, 12)

    # 4. Inode Table (Blocks 5..20)
    write_inode(
        img,
        INO_ROOT,
        mode=0x41ED,
        size=BLOCK_SIZE,
        links_count=2,
        blocks_512=2,
        block0=BLK_ROOT_DIR,
    )
    write_inode(
        img,
        INO_HELLO,
        mode=0x81A4,
        size=len(HELLO_PAYLOAD),
        links_count=1,
        blocks_512=2,
        block0=BLK_HELLO_DATA,
    )

    # 5. Root Directory (Block 21)
    dir_off = BLK_ROOT_DIR * BLOCK_SIZE
    write_dir_entry(img, dir_off + 0, INO_ROOT, 12, EXT2_FT_DIR, b".")
    write_dir_entry(img, dir_off + 12, INO_ROOT, 12, EXT2_FT_DIR, b"..")
    write_dir_entry(img, dir_off + 24, INO_HELLO, 1000, EXT2_FT_REG_FILE, HELLO_NAME)

    # 6. Data block for hello.txt (Block 22)
    data_off = BLK_HELLO_DATA * BLOCK_SIZE
    img[data_off : data_off + len(HELLO_PAYLOAD)] = HELLO_PAYLOAD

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
