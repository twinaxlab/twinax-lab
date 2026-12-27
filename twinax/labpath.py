"""What a lab's file and address are, said in one place. A lab is the file `<name>.yaml` in the labs folder, and its
address inside twinax is that file's path under the folder ("/CCNA/ospf.yaml"). Scripts written for the compatible API
know the old ending ("/CCNA/ospf.unl"): api() makes it, address() takes it back. A bookmark, a script or a record kept
from before may hold either, so whatever comes from outside goes through address() first."""
import os
import re

END, OLD = ".yaml", ".unl"


def is_lab(name):
    """Is this the name (or path) of a lab's file? Hidden files are never labs (they are writes under way)."""
    n = os.path.basename(str(name))
    return n.endswith(END) and len(n) > len(END) and not n.startswith(".")


def names_lab(path):
    """Does this address name a lab, in either ending? (the folder lock judges a lab by the folder that holds it)"""
    return str(path).endswith((END, OLD))


def address(path):
    """The lab address inside twinax of an address in either ending; anything else (None, a folder) as it is."""
    return path[:-len(OLD)] + END if isinstance(path, str) and path.endswith(OLD) else path


def api(path):
    """The same lab's address for the compatible API."""
    return path[:-len(END)] + OLD if isinstance(path, str) and path.endswith(END) else path


def name(path):
    """The lab's name: its file's name without the ending."""
    n = os.path.basename(str(path))
    return n[:-len(END)] if n.endswith(END) else n[:-len(OLD)] if n.endswith(OLD) else n


_VERSION = re.compile(rb"^version:[ \t]*\d+(?:[ \t]+#.*|[ \t]*)\r?$", re.M)
# a lab's file while it is written: hidden, beside the lab (labs, engine, snapshots, eveapi, labstore)
TEMP = re.compile(r"\.(?:.*\.)?(?:twinax-\d+|[0-9a-f]{32}(?:\.twinax)?|twinax-restore|twx|lab-\w+\.twinax)\.tmp")


def foreign(path):
    """A `.yaml` in the labs folder that is another program's file (a compose or containerlab file put there): never shown
    or read as a lab. A file that is empty or cannot be read is a damaged lab, and is shown as one."""
    if not str(path).endswith(END):
        return False
    try:
        with open(path, "rb") as f:
            return foreign_text(f.read(65536))
    except OSError:
        return False


def foreign_text(head):
    """The same for the first bytes of a `.yaml` from elsewhere (a member of an archive)."""
    s = head.removeprefix(b"\xef\xbb\xbf").lstrip()
    return bool(s) and s[:1] != b"<" and not _VERSION.search(head)
