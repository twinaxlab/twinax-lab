"""A tiny certificate authority for the cluster, using the openssl CLI (present on every Linux twinax runs on).

The master owns the CA; it signs its own listener certificate and one client certificate per member (CN = member id).
Keys are EC P-256, files 0600 in a 0700 directory."""
import contextlib, errno, hashlib, os, secrets, ssl, subprocess, tempfile, threading

DAYS = "3650"
PKI_FILES = ("ca.pem", "ca.key", "server.pem", "server.key")
# Held while the PKI files are made, used or replaced (backup.restore takes it too): a cluster thread that found ca.pem
# gone in the middle of a restore made a new CA over the live one and cut every member off (2026-11-29 21:40).
LOCK = threading.RLock()


def _run(*args):
    subprocess.run(["openssl", *args], check=True, capture_output=True, timeout=30)


def _text(text):
    """make() for _made: the text written and flushed to disk, so a full disk raises here, not at a silent close."""
    def make(p):
        with open(p, "w") as f:
            f.write(text)
            f.flush()
            os.fsync(f.fileno())
    return make


def _whole(path):
    """Is it there with a whole PEM text in it? A full disk left an empty ca.key, taken for the key ever after (Duet A-506)."""
    try:
        with open(path, encoding="ascii", errors="replace") as f:
            text = f.read()
        return "-----BEGIN " in text and text.rstrip().endswith("-----")
    except OSError:
        return False


def _pair(cert, key):
    """Are both there, and one another's? A disk that filled between the two writes left two whole files that never load."""
    try:
        ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER).load_cert_chain(cert, key)
        return True
    except (OSError, ValueError):                             # ssl.SSLError is an OSError
        return False


def _made(path, make, mode=None):
    """make(tmp) writes the file; it appears at path whole or not at all."""
    tmp = path + ".part"
    make(tmp)
    if not _whole(tmp):                                       # openssl ends well over a full disk
        with contextlib.suppress(OSError):
            os.remove(tmp)
        raise OSError(errno.ENOSPC, "it could not be written whole: is the disk full?", path)
    if mode is not None:
        os.chmod(tmp, mode)
    os.replace(tmp, path)


def ensure_ca(d):
    """CA certificate and key under d (created once). Returns (ca_cert_path, ca_key_path).
    A key without its certificate gets the certificate back from the key; a certificate without its key is refused:
    a new key would make every member's certificate worthless."""
    os.makedirs(d, mode=0o700, exist_ok=True)
    cert, key = os.path.join(d, "ca.pem"), os.path.join(d, "ca.key")
    with LOCK:
        if _whole(cert) and _whole(key):
            return cert, key
        if _whole(cert):
            raise RuntimeError(f"the cluster CA key {key} is missing or damaged: put it back (a new one would cut every member off)")
        if not _whole(key):
            # it signed (its listener's certificate is there): only the admin may give it up
            if os.path.exists(cert) and os.path.getsize(cert) or _whole(os.path.join(d, "server.pem")):
                raise RuntimeError(f"the cluster's {cert} and {key} are missing or damaged: put both back from a backup")
            _made(key, lambda p: _run("ecparam", "-name", "prime256v1", "-genkey", "-noout", "-out", p), 0o600)
        _made(cert, lambda p: _run("req", "-x509", "-new", "-key", key, "-sha256", "-days", DAYS, "-subj", "/CN=twinax cluster CA",
                                   "-addext", "basicConstraints=critical,CA:TRUE", "-addext", "keyUsage=critical,keyCertSign,cRLSign",
                                   "-addext", "subjectKeyIdentifier=hash", "-out", p))
    return cert, key


def _pub(kind, path):
    out = subprocess.run(["openssl", kind, "-in", path, *(("-noout", "-pubkey") if kind == "x509" else ("-pubout",))],
                         check=True, capture_output=True, timeout=30).stdout
    return out


def matching_set(d):
    """True when d holds all four PKI files and they belong together: the CA key is the CA certificate's, the listener's
    key is its certificate's, and the listener's certificate was signed by that CA."""
    f = {n: os.path.join(d, n) for n in PKI_FILES}
    if not all(os.path.isfile(p) for p in f.values()):
        return False
    try:
        return (_pub("x509", f["ca.pem"]) == _pub("pkey", f["ca.key"])
                and _pub("x509", f["server.pem"]) == _pub("pkey", f["server.key"])
                and subprocess.run(["openssl", "verify", "-CAfile", f["ca.pem"], f["server.pem"]], capture_output=True,
                                   timeout=30).returncode == 0)
    except (subprocess.SubprocessError, OSError):
        return False


def issue(d, name):
    """A certificate signed by the CA for CN=name. Returns (cert_pem, key_pem) as text; nothing is left on disk."""
    with LOCK:
        return _issue(d, name)


def _issue(d, name):
    ca_cert, ca_key = ensure_ca(d)
    with tempfile.TemporaryDirectory(dir=d) as t:
        key, csr, crt = (os.path.join(t, f) for f in ("k.pem", "r.csr", "c.pem"))
        _run("ecparam", "-name", "prime256v1", "-genkey", "-noout", "-out", key)
        _run("req", "-new", "-key", key, "-subj", f"/CN={name}", "-out", csr)
        ext = os.path.join(t, "ext.cnf")                       # strict TLS stacks (Python 3.13+) require these
        with open(ext, "w") as f:
            f.write("basicConstraints=critical,CA:FALSE\nkeyUsage=critical,digitalSignature\n"
                    "extendedKeyUsage=serverAuth,clientAuth\nsubjectKeyIdentifier=hash\nauthorityKeyIdentifier=keyid\n"
                    f"subjectAltName=DNS:{name}\n")
        # a random number: openssl's own counter file, left empty by a power cut, refused every later certificate (Duet V-50)
        _run("x509", "-req", "-in", csr, "-CA", ca_cert, "-CAkey", ca_key, "-set_serial", "0x" + secrets.token_hex(16), "-sha256", "-days", DAYS,
             "-extfile", ext, "-out", crt)
        with open(crt) as fc, open(key) as fk:
            return fc.read(), fk.read()


def server_files(d, name="twinax-master"):
    """The listener's own certificate and key (issued once). Returns (cert_path, key_path)."""
    cert, key = os.path.join(d, "server.pem"), os.path.join(d, "server.key")
    with LOCK:
        if not _pair(cert, key):
            c, k = issue(d, name)
            _made(key, _text(k), 0o600)
            _made(cert, _text(c))
    return cert, key


def fingerprint(cert_path):
    """sha256 (hex) of the certificate in DER form: what a joining agent pins before it trusts the master."""
    return hashlib.sha256(ssl.PEM_cert_to_DER_cert(open(cert_path).read())).hexdigest()
