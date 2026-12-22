"""The NVRAM file of an IOL device (nvram_<its number>): its startup config inside. One copy for the master (cfgrunner reads
a saved config out of it) and the agent (a first boot's startup config is written into it, launcher.iol_day0)."""
import struct

# The NVRAM image of an IOL device, as the open tools that read and write it describe it (the GNS3 project's notes on
# the format; no code of theirs is here): a 36-byte header (magic 0xABCD, format 1 = plain text, a checksum, the IOS
# version, start and end addresses, the length), the config text, then the private config behind its own 16-byte header.
NVRAM_BASE = 0x10000000


def _nvram_sum(data):
    """The one's-complement sum of the image's 16-bit words, the checksum's own two bytes left out."""
    total = sum(struct.unpack_from(f">{len(data) // 2}H", data))
    total -= struct.unpack_from(">H", data, 4)[0]
    while total >> 16:
        total = (total & 0xFFFF) + (total >> 16)
    return total ^ 0xFFFF


def holds_config(head):
    """Does an NVRAM image (its first bytes are enough) hold a saved config, in any format (compressed included)? IOS
    leaves a blank header in one it made with nothing saved (seen 12-11 on an IOL booted with `-c`)."""
    return len(head) >= 2 and struct.unpack_from(">H", head, 0)[0] == 0xABCD


def nvram_read(image):
    """The startup config in an IOL NVRAM image -> text, or None when the image holds none."""
    b = bytes(image)
    if len(b) < 36 or struct.unpack_from(">H", b, 0)[0] != 0xABCD:
        return None
    fmt, length = struct.unpack_from(">H", b, 2)[0], struct.unpack_from(">I", b, 16)[0]
    if fmt != 1 or length <= 0 or 36 + length > len(b):
        return None                              # empty, cut short or compressed: nothing that can be read as text here
    return b[36:36 + length].rstrip(b"\x00").decode("utf-8", "replace")


def nvram_write(text, size_kb=1024, private=b"", ios=0x0F04):
    """An IOL NVRAM image of `size_kb` KiB holding `text` as the startup config."""
    body = text.encode("utf-8") if isinstance(text, str) else bytes(text)
    out = bytearray(struct.pack(">HHHH", 0xABCD, 1, 0, ios))
    out += struct.pack(">III", NVRAM_BASE + 36, NVRAM_BASE + 36 + len(body), len(body)) + bytes(16) + body
    out += bytes(-len(out) % 4)
    out += struct.pack(">HH", 0xFEDC, 1) + struct.pack(">III", NVRAM_BASE + len(out) + 16, NVRAM_BASE + len(out) + 16 + len(private), len(private))
    out += bytes(private)
    size = int(size_kb) * 1024
    if len(out) > size:
        raise ValueError(f"the saved config ({len(body)} bytes) does not fit the device's {size_kb} KB of NVRAM")
    out += bytes(size - len(out))
    struct.pack_into(">H", out, 4, _nvram_sum(out))
    return bytes(out)
