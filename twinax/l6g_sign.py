"""Ed25519 signatures of twinax release files (RFC 8032), in plain Python: no library to install on any node, the same
code on every distro and processor. Written from the RFC's math (section 5.1); checked against its test vectors.

Speed is not a concern here: one signature over a release's manifest is checked per update (a few ms).
  sign(secret32, message) -> 64-byte signature         (tools/l6g-release.py, on the release builder's machine only)
  public_of(secret32) -> 32-byte public key
  verify(public32, message, signature) -> bool          (the master, before anything of a release is used)
"""
import hashlib

P = 2 ** 255 - 19
L = 2 ** 252 + 27742317777372353535851937790883648493
D = -121665 * pow(121666, P - 2, P) % P
I = pow(2, (P - 1) // 4, P)                     # sqrt(-1)


def _h(b):
    return hashlib.sha512(b).digest()


def _x_of(y, sign):
    """The x of a point from its y and the sign bit of x (RFC 8032 5.1.3), or None when there is none."""
    if y >= P:
        return None
    u, v = (y * y - 1) % P, (D * y * y + 1) % P
    x = (u * pow(v, 3, P) * pow(u * pow(v, 7, P), (P - 5) // 8, P)) % P
    if (v * x * x - u) % P:
        if (v * x * x + u) % P:
            return None
        x = x * I % P
    if x == 0 and sign:
        return None
    return P - x if (x & 1) != sign else x


# points in extended coordinates (X, Y, Z, T), x = X/Z, y = Y/Z, x*y = T/Z
def _add(a, b):
    A = (a[1] - a[0]) * (b[1] - b[0]) % P
    B = (a[1] + a[0]) * (b[1] + b[0]) % P
    C = 2 * a[3] * b[3] * D % P
    Dd = 2 * a[2] * b[2] % P
    E, F, G, H = B - A, Dd - C, Dd + C, B + A
    return (E * F % P, G * H % P, F * G % P, E * H % P)


def _mul(s, pt):
    q = (0, 1, 1, 0)
    while s:
        if s & 1:
            q = _add(q, pt)
        pt = _add(pt, pt)
        s >>= 1
    return q


def _eq(a, b):
    return (a[0] * b[2] - b[0] * a[2]) % P == 0 and (a[1] * b[2] - b[1] * a[2]) % P == 0


_GY = 4 * pow(5, P - 2, P) % P
_GX = _x_of(_GY, 0)
G = (_GX, _GY, 1, _GX * _GY % P)


def _enc(pt):
    zi = pow(pt[2], P - 2, P)
    x, y = pt[0] * zi % P, pt[1] * zi % P
    return int.to_bytes(y | ((x & 1) << 255), 32, "little")


def _dec(b):
    if len(b) != 32:
        return None
    y = int.from_bytes(b, "little")
    sign, y = y >> 255, y & ((1 << 255) - 1)
    x = _x_of(y, sign)
    return None if x is None else (x, y, 1, x * y % P)


def _expand(secret):
    if len(secret) != 32:
        raise ValueError("an Ed25519 secret key is 32 bytes")
    h = _h(secret)
    a = int.from_bytes(h[:32], "little")
    a &= (1 << 254) - 8
    a |= 1 << 254
    return a, h[32:]


def public_of(secret):
    return _enc(_mul(_expand(secret)[0], G))


def sign(secret, msg):
    a, prefix = _expand(secret)
    A = _enc(_mul(a, G))
    r = int.from_bytes(_h(prefix + msg), "little") % L
    R = _enc(_mul(r, G))
    k = int.from_bytes(_h(R + A + msg), "little") % L
    return R + int.to_bytes((r + k * a) % L, 32, "little")


def weak(public):
    """True for a public key no secret key stands behind: not a point, or one of the 8 points of small order (the
    identity, all-zero ...). With one of those, s*G = R is a signature of any message (audit 12-13, E1b-14)."""
    try:
        A = _dec(bytes(public))
    except (TypeError, ValueError):
        return True
    return A is None or _eq(_mul(8, A), (0, 1, 1, 0))


def verify(public, msg, sig):
    """True only for a valid signature of `msg` by `public`. Never raises on bad input (a bad key or signature is False)."""
    try:
        if len(public) != 32 or len(sig) != 64 or weak(public):
            return False
        A, R = _dec(bytes(public)), _dec(bytes(sig[:32]))
        s = int.from_bytes(sig[32:], "little")
        if A is None or R is None or s >= L:
            return False
        k = int.from_bytes(_h(bytes(sig[:32]) + bytes(public) + bytes(msg)), "little") % L
        return _eq(_mul(s, G), _add(R, _mul(k, A)))
    except (TypeError, ValueError):
        return False
