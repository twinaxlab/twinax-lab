"""Docker's newer image store, read from a disk (cutover 12-10): since Docker 29 a new install keeps its images and the
containers' writable layers in containerd's folders, not under /var/lib/docker/image and overlay2. Read that way only, an
EVE server's images were in no list at all, without a word.

Names and snapshots are in two bbolt databases (read here from bbolt's documented file format: pages of sorted keys, a
bucket being a key whose value is another tree); the images themselves are the files a registry gave, by their sha256."""
import io, mmap, struct, urllib.parse

from .common import Source

ROOT = "/var/lib/containerd"
META, CONTENT, SNAPS = "io.containerd.metadata.v1.bolt/meta.db", "io.containerd.content.v1.content/blobs/sha256", "io.containerd.snapshotter.v1.overlayfs"
MAGIC, BRANCH, LEAF, BUCKET = 0xED0CDAED, 1, 2, 1


class Bolt:
    """A bbolt file, read only. Every offset is checked and what is read in all has a limit (recheck 5, F4: overlapping
    entries could claim terabytes): a damaged or made-up file is a ValueError, never a loop or a full memory."""
    def __init__(self, f):
        try:
            self.d = mmap.mmap(f.fileno(), 0, access=mmap.ACCESS_READ)
        except (OSError, ValueError) as e:
            raise ValueError(f"not a bbolt file ({e})")
        metas, self.left = [], min(8 * len(self.d), 1 << 28) + (1 << 20)     # a whole reading passes over the file a few times
        size = self._u("<I", 24)[0] if self._u("<I", 16)[0] == MAGIC else 4096
        if not 512 <= size <= 1 << 20:
            raise ValueError("not a bbolt file")
        for at in (0, size):                             # two copies, written in turn: the newest whole one counts
            magic, ver, page, _, root, _, _, _, tx, check = self._u("<IIIIQQQQQQ", at + 16)
            h = 0xcbf29ce484222325
            for b in self.d[at + 16:at + 72]:
                h = (h ^ b) * 0x100000001b3 & 0xffffffffffffffff
            if magic == MAGIC and ver == 2 and h == check and page == size:
                metas.append((tx, root))
        if not metas:
            raise ValueError("not a whole bbolt file")
        self.page, self.root = size, (max(metas)[1], None)

    def close(self):
        self.d.close()

    def _u(self, fmt, at):
        try:
            return struct.unpack_from(fmt, self.d, at)
        except (struct.error, OverflowError):
            raise ValueError("a bbolt page points outside its file")

    def _spend(self, n):
        self.left -= n
        if self.left < 0:
            raise ValueError("a bbolt file says it holds more than it can")

    def _cut(self, at, n):
        self._spend(n)
        if at + n > len(self.d):
            raise ValueError("a bbolt page points outside its file")
        return self.d[at:at + n]

    def items(self, bucket=None):
        """(key, value) of a bucket in order; a value is bytes, or a bucket to pass here again."""
        pgid, inline = bucket or self.root
        todo, seen = [inline if inline is not None else pgid * self.page], set()
        while todo:
            at = todo.pop()
            if at in seen:
                raise ValueError("a bbolt tree leads back to itself")
            seen.add(at)
            _, flags, count, _ = self._u("<QHHI", at)
            self._spend(16)
            if flags & BRANCH:
                self._spend(16 * count)
                todo += [self._u("<IIQ", at + 16 + 16 * i)[2] * self.page for i in reversed(range(count))]
            elif flags & LEAF:
                for i in range(count):
                    e = at + 16 + 16 * i
                    kind, pos, ks, vs = self._u("<IIII", e)
                    self._spend(16)
                    key, v = self._cut(e + pos, ks), e + pos + ks
                    if kind & BUCKET:
                        root = self._u("<QQ", v)[0]
                        yield key, (root, None if root else v + 16)      # a small bucket's page is inside its value
                    else:
                        yield key, self._cut(v, vs)
            else:
                raise ValueError("a bbolt page of an unknown kind")

    def at(self, *path, start=None):
        """The bucket or value under these keys, or None."""
        here = start
        for p in path:
            if isinstance(here, bytes):
                return None
            here = next((v for k, v in self.items(here) if k == p.encode()), None)
            if here is None:
                return None
        return here


def _varint(b):
    n = 0
    for i, x in enumerate(b[:10] if isinstance(b, bytes) else b""):
        n |= (x & 127) << 7 * i
        if x < 128:
            return n
    return None


class Engine:
    """What Docker keeps in containerd (namespace "moby"): images {name: digest} and each container's writable layer."""
    def __init__(self, src, root=ROOT):
        self.src, self.root, self.images, self.layers = src, root, {}, {}
        with src.open(Source.join(root, META)) as f:
            db = Bolt(f)
            try:
                top = db.at("v1", "moby", "images")
                for name, b in db.items(top) if top else ():
                    digest = None if isinstance(b, bytes) else db.at("target", "digest", start=b)
                    if isinstance(digest, bytes) and not name.startswith(b"moby-dangling@"):      # an untagged leftover
                        self.images[name.decode("utf-8", "replace")] = digest.decode("ascii", "replace")
                snaps = db.at("v1", "moby", "snapshots", "overlayfs")
                keys = {k.decode("utf-8", "replace"): db.at("name", start=b) for k, b in db.items(snaps)
                        if not isinstance(b, bytes)} if snaps else {}
            finally:
                db.close()
        meta = Source.join(root, SNAPS, "metadata.db")
        if keys and src.isfile(meta):
            with src.open(meta) as f:
                db = Bolt(f)
                try:
                    top = db.at("v1", "snapshots")
                    ids = {k: _varint(db.at("id", start=b)) for k, b in db.items(top) if not isinstance(b, bytes)} if top else {}
                finally:
                    db.close()
            self.layers = {k: Source.join(root, SNAPS, "snapshots", str(ids[n]), "fs") for k, n in keys.items() if ids.get(n) is not None}

    def blob(self, digest):
        kind, _, h = str(digest).partition(":")
        return Source.join(self.root, CONTENT, h) if kind == "sha256" and len(h) == 64 and h.isalnum() else None

    def http(self, digest):
        """The store as a registry holding one image, for registry.Store(http=...): its own pull then picks this machine's
        build and checks every file against its sha256, as it does for a download."""
        def ask(url, headers=None, auth=None, method="GET"):
            ref = urllib.parse.urlsplit(url).path.rsplit("/", 1)[-1]
            path = self.blob(ref if ref.startswith("sha256:") else digest)
            if not path or not self.src.isfile(path):
                return 404, {}, io.BytesIO()
            return 200, {}, self.src.open(path)
        return ask
