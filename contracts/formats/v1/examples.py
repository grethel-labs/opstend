#!/usr/bin/env python3
"""Computes the worked examples of docs/architecture/formats.md and checks them with a checker of its own.
TEST KEYS ONLY: every key comes from a fixed, public seed ("TEST ONLY ..."). Never use one of them.
  examples.py            writes examples.json and keys-example.age, then checks
  examples.py --check    compares with the existing examples.json and opens keys-example.age
  examples.py --age F    also reads the example of the age specification (C2SP age.md)
Needs the Python package cryptography and openssl 3.5 or newer (ML-DSA-65, ML-KEM-768)."""
import base64, copy, hashlib, hmac, json, os, re, subprocess, sys, tempfile
from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec, ed25519, padding, rsa, x25519
from cryptography.hazmat.primitives.ciphers.aead import ChaCha20Poly1305
from cryptography.hazmat.primitives.kdf.hkdf import HKDF, HKDFExpand

HERE = os.path.dirname(os.path.abspath(__file__))
b64u = lambda b: base64.urlsafe_b64encode(b).rstrip(b"=").decode()
unb64u = lambda s: base64.urlsafe_b64decode(s + "=" * (-len(s) % 4))
seed = lambda name: hashlib.sha256(b"TEST ONLY " + name.encode()).digest()

# ---------------------------------------------------------------- canonical JSON (RFC 8785, a smaller set of values)
class Bad(Exception): pass
def jcs(v):
    if v is True: return "true"
    if v is False: return "false"
    if isinstance(v, int):
        if abs(v) > 2**53 - 1: raise Bad("number too large")
        return str(v)
    if isinstance(v, str):
        try: v.encode("utf-8")
        except UnicodeEncodeError: raise Bad("lone surrogate")
        return json.dumps(v, ensure_ascii=False)
    if isinstance(v, list): return "[" + ",".join(map(jcs, v)) + "]"
    if isinstance(v, dict):
        return "{" + ",".join(jcs(k) + ":" + jcs(v[k]) for k in sorted(v, key=lambda k: k.encode("utf-16-be"))) + "}"
    raise Bad(f"not allowed: {type(v).__name__}")   # null, fractions
def parse(text):
    def pairs(p):
        if len({k for k, _ in p}) != len(p): raise Bad("duplicate name")
        return dict(p)
    def no(x): raise Bad("not allowed: " + x)
    def integer(x):
        if x == "-0": raise Bad("minus zero")
        return int(x)
    v = json.loads(text, object_pairs_hook=pairs, parse_float=no, parse_constant=no, parse_int=integer)
    jcs(v); return v
def raw(purpose, obj): return hashlib.sha384(b"opstend:" + purpose.encode() + b":v1\0" + jcs(obj).encode()).digest()
def D(purpose, obj): return "sha384:" + raw(purpose, obj).hex()

# ---------------------------------------------------------------- ML-DSA-65 and ML-KEM-768 through openssl
def ossl(*a, data=None):
    r = subprocess.run(["openssl", *a], input=data, capture_output=True)
    return r.returncode, r.stdout
def files(*bs):
    d = tempfile.mkdtemp(); out = []
    for i, b in enumerate(bs):
        p = f"{d}/{i}"; open(p, "wb").write(b); out.append(p)
    return out
def pq_key(alg, s):
    rc, der = ossl("genpkey", "-algorithm", alg, "-pkeyopt", "hexseed:" + s.hex(), "-outform", "DER"); assert rc == 0
    rc, pub = ossl("pkey", "-inform", "DER", "-pubout", "-outform", "DER", data=der); assert rc == 0
    return der, pub
class MlDsa:
    alg = "ML-DSA-65"
    def __init__(s, sd): s.der, s.spki = pq_key("ML-DSA-65", sd); s.public = s.spki[-1952:]
    def sign(s, m):
        k, f = files(s.der, m)
        rc, sig = ossl("pkeyutl", "-sign", "-rawin", "-keyform", "DER", "-inkey", k, "-in", f, "-pkeyopt", "deterministic:1"); assert rc == 0 and len(sig) == 3309
        return sig
SPKI_MLDSA = bytes.fromhex("308207b2300b0609608648016503040312038207a100")
def mldsa_ok(public, m, sig):
    k, f, g = files(SPKI_MLDSA + public, m, sig)
    return ossl("pkeyutl", "-verify", "-rawin", "-pubin", "-keyform", "DER", "-inkey", k, "-in", f, "-sigfile", g)[0] == 0

# ---------------------------------------------------------------- passkeys
def cbor(v):
    def head(t, n): return bytes([t << 5 | n]) if n < 24 else bytes([t << 5 | 24, n]) if n < 256 else bytes([t << 5 | 25]) + n.to_bytes(2, "big")
    if isinstance(v, int): return head(0, v) if v >= 0 else head(1, -1 - v)
    if isinstance(v, bytes): return head(2, len(v)) + v
    return head(5, len(v)) + b"".join(cbor(k) + cbor(x) for k, x in v)
def prime(s, bits=1024):
    x = b"".join(hashlib.sha256(s + bytes([i])).digest() for i in range(bits // 256)); n = int.from_bytes(x, "big") | 3 << bits - 2 | 1
    while True:
        if all(n % p for p in (3, 5, 7, 11, 13, 17, 19, 23, 29, 31)) and (n - 1) % 65537 and pow(2, n - 1, n) == 1:
            d, r = n - 1, 0
            while d % 2 == 0: d //= 2; r += 1
            for a in range(2, 40):
                y = pow(a, d, n)
                if y in (1, n - 1): continue
                for _ in range(r - 1):
                    y = y * y % n
                    if y == n - 1: break
                else: break
            else: return n
        n += 2
class Passkey:
    def __init__(s, alg, name):
        s.alg, s.cred = alg, hashlib.sha256(b"TEST ONLY credential " + name.encode()).digest()[:16]
        if alg == "ES256":
            s.k = ec.derive_private_key(int.from_bytes(seed(name), "big") % (2**255), ec.SECP256R1()); n = s.k.public_key().public_numbers()
            s.public = cbor([(1, 2), (3, -7), (-1, 1), (-2, n.x.to_bytes(32, "big")), (-3, n.y.to_bytes(32, "big"))])
        elif alg == "EdDSA":
            s.k = ed25519.Ed25519PrivateKey.from_private_bytes(seed(name))
            s.public = cbor([(1, 1), (3, -8), (-1, 6), (-2, s.k.public_key().public_bytes_raw())])
        else:
            p, q = prime(seed(name + " p")), prime(seed(name + " q")); e = 65537; d = pow(e, -1, (p - 1) * (q - 1))
            s.k = rsa.RSAPrivateNumbers(p, q, d, d % (p - 1), d % (q - 1), pow(q, -1, p), rsa.RSAPublicNumbers(e, p * q)).private_key()
            s.public = cbor([(1, 3), (3, -257), (-1, (p * q).to_bytes(256, "big")), (-2, b"\1\0\1")])
    def sign(s, digest, host, origin=None, flags=0x05, cross=False, typ="webauthn.get"):
        cd = ('{"type":"%s","challenge":"%s","origin":"%s","crossOrigin":%s}' % (typ, b64u(digest), origin or "https://" + host, str(cross).lower())).encode()
        ad = hashlib.sha256(host.encode()).digest() + bytes([flags]) + (0).to_bytes(4, "big")
        m = ad + hashlib.sha256(cd).digest()
        if s.alg == "ES256": v = s.k.sign(m, ec.ECDSA(hashes.SHA256(), deterministic_signing=True))
        elif s.alg == "EdDSA": v = s.k.sign(m)
        else: v = s.k.sign(m, padding.PKCS1v15(), hashes.SHA256())
        return {"signer": key_id(s), "method": "passkey", "alg": s.alg, "value": b64u(v), "authenticator_data": b64u(ad), "client_data_json": b64u(cd)}
def key_id(k): return D("key", {"alg": k.alg, "public": b64u(k.public)})
def plain(k, method, digest): return {"signer": key_id(k), "method": method, "alg": k.alg, "value": b64u(k.sign(digest))}
HALF = {"ledger-entry": "ledger", "once-proof": "once"}
def both(sign, entry, once):
    """ONE signature for a ledger entry and a once-proof: what is signed is D("joint", {ledger, once})."""
    j = {"ledger": entry, "once": once}; return dict(sign(raw("joint", j)), joint=j)

def uncbor(b):
    def one(i):
        t, n = b[i] >> 5, b[i] & 31; i += 1
        if n == 24: n = b[i]; i += 1
        elif n == 25: n = int.from_bytes(b[i:i + 2], "big"); i += 2
        if t == 0: return n, i
        if t == 1: return -1 - n, i
        if t == 2: return b[i:i + n], i + n
        o = {}
        for _ in range(n):
            k, i = one(i); o[k], i = one(i)
        return o, i
    return one(0)[0]
def check(purpose, digest, sig, keys):
    """The checker: exactly the steps of formats.md 3. Returns None or why it refuses."""
    if "joint" in sig:
        j = sig["joint"]
        if set(j) != {"ledger", "once"} or purpose not in HALF or j[HALF[purpose]] != "sha384:" + digest.hex(): return "joint"
        digest = raw("joint", j)
    k = keys.get(sig["signer"])
    if not k: return "signer"
    if sig["alg"] != k["alg"] or sig["method"] != k["method"]: return "alg"
    v = unb64u(sig["value"])
    if k["method"] != "passkey": return None if mldsa_ok(unb64u(k["public"]), digest, v) else "value"
    ad, cd = unb64u(sig["authenticator_data"]), unb64u(sig["client_data_json"])
    c = json.loads(cd.decode("utf-8-sig"))
    if c["type"] != "webauthn.get": return "type"
    if c["challenge"] != b64u(digest): return "challenge"
    if c["origin"] != "https://" + k["rp_id"]: return "origin"
    if c.get("crossOrigin") or "topOrigin" in c: return "crossOrigin"
    if len(ad) < 37 or ad[:32] != hashlib.sha256(k["rp_id"].encode()).digest(): return "rp_id"
    if not ad[32] & 1: return "user not present"
    if not ad[32] & 4: return "user not verified"
    if ad[32] & 16 and not ad[32] & 8: return "backup flags"
    m, p = ad + hashlib.sha256(cd).digest(), uncbor(unb64u(k["public"]))
    try:
        if k["alg"] == "ES256": ec.EllipticCurvePublicNumbers(int.from_bytes(p[-2], "big"), int.from_bytes(p[-3], "big"), ec.SECP256R1()).public_key().verify(v, m, ec.ECDSA(hashes.SHA256()))
        elif k["alg"] == "EdDSA": ed25519.Ed25519PublicKey.from_public_bytes(p[-2]).verify(v, m)
        elif k["alg"] == "RS256": rsa.RSAPublicNumbers(int.from_bytes(p[-2], "big"), int.from_bytes(p[-1], "big")).public_key().verify(v, m, padding.PKCS1v15(), hashes.SHA256())
        else: return "alg"
    except InvalidSignature: return "value"

# ---------------------------------------------------------------- paper code
CH = "qpzry9x8gf2tvdw0s3jn54khce6mua7l"
def polymod(vs):
    c = 1
    for v in vs:
        t = c >> 25; c = (c & 0x1ffffff) << 5 ^ v
        for i, g in enumerate((0x3b6a57b2, 0x26508e6d, 0x1ea119fa, 0x3d4233dd, 0x2a1462b3)): c ^= g if t >> i & 1 else 0
    return c
expand = lambda h: [ord(c) >> 5 for c in h] + [0] + [ord(c) & 31 for c in h]
def to5(b):
    n = int.from_bytes(b, "big"); pad = -len(b) * 8 % 5; n <<= pad; k = (len(b) * 8 + pad) // 5
    return [n >> 5 * (k - 1 - i) & 31 for i in range(k)]
def from5(d, size):
    n = 0
    for v in d: n = n << 5 | v
    pad = len(d) * 5 - size * 8
    if pad < 0 or n & (1 << pad) - 1: raise Bad("padding")
    return (n >> pad).to_bytes(size, "big")
def bech(h, d, const):
    p = polymod(expand(h) + d + [0] * 6) ^ const
    return h + "1" + "".join(CH[v] for v in d + [p >> 5 * (5 - i) & 31 for i in range(6)])
M = 0x2bc830a3
def code_text(b, part=0):
    s = bech("opstend", [part] + to5(b), M).upper(); return s[:8] + " " + " ".join(s[8:][i:i + 4] for i in range(0, 59, 4))
def code_read(t):
    t = re.sub(r"[\s-]", "", t).lower()
    if len(t) != 67 or not t.startswith("opstend1") or any(c not in CH for c in t[8:]): raise Bad("form")
    d = [CH.index(c) for c in t[8:]]
    if polymod(expand("opstend") + d) != M: raise Bad("checksum")
    if d[0] > 2: raise Bad("version")
    return d[0], from5(d[1:-6], 32)
def hk(ikm, info): return HKDF(hashes.SHA256(), 32, b"opstend:code:v1", info.encode()).derive(ikm)

# ---------------------------------------------------------------- age with mlkem768x25519 (HPKE, RFC 9180)
def xwing(sk):
    x = hashlib.shake_256(sk).digest(96); der, pub = pq_key("ML-KEM-768", x[:64]); xs = x25519.X25519PrivateKey.from_private_bytes(x[64:])
    return der, xs, pub[-1184:] + xs.public_key().public_bytes_raw()
def recipient(sk): return bech("age1pq", to5(xwing(sk)[2]), 1)
def identity(sk): return bech("age-secret-key-pq-", to5(sk), 1).upper()
def hpke(ss):
    s = b"HPKE" + (0x647a).to_bytes(2, "big") + b"\0\1\0\3"; H = hashes.SHA256()
    ext = lambda salt, l, ikm: hmac.new(salt or bytes(32), b"HPKE-v1" + s + l + ikm, "sha256").digest()
    exp = lambda prk, l, info, n: HKDFExpand(H, n, n.to_bytes(2, "big") + b"HPKE-v1" + s + l + info).derive(prk)
    ctx = b"\0" + ext(b"", b"psk_id_hash", b"") + ext(b"", b"info_hash", b"age-encryption.org/mlkem768x25519"); sec = ext(ss, b"secret", b"")
    return exp(sec, b"key", ctx, 32), exp(sec, b"base_nonce", ctx, 12)
combine = lambda sm, sx, ct, pk: hashlib.sha3_256(sm + sx + ct + pk + b"\\.//^\\").digest()
b64 = lambda b: base64.b64encode(b).rstrip(b"=").decode(); unb64 = lambda s: base64.b64decode(s + "=" * (-len(s) % 4))
def wrap(pk, file_key, n):
    k, = files(bytes.fromhex("308204b2300b0609608648016503040402038204a100") + pk[:1184]); e, sec = k + ".e", k + ".s"
    assert ossl("pkeyutl", "-encap", "-pubin", "-keyform", "DER", "-inkey", k, "-out", e, "-secret", sec)[0] == 0
    eph = x25519.X25519PrivateKey.from_private_bytes(seed(f"ephemeral {n}")); ct = eph.public_key().public_bytes_raw()
    sx = eph.exchange(x25519.X25519PublicKey.from_public_bytes(pk[1184:]))
    key, nonce = hpke(combine(open(sec, "rb").read(), sx, ct, pk[1184:])); return open(e, "rb").read() + ct, ChaCha20Poly1305(key).encrypt(nonce, file_key, b"")
def unwrap(sk, enc, body):
    der, xs, pk = xwing(sk); k, c = files(der, enc[:1088])
    assert ossl("pkeyutl", "-decap", "-keyform", "DER", "-inkey", k, "-in", c, "-secret", c + ".s")[0] == 0
    sx = xs.exchange(x25519.X25519PublicKey.from_public_bytes(enc[1088:]))
    key, nonce = hpke(combine(open(c + ".s", "rb").read(), sx, enc[1088:], pk[1184:])); return ChaCha20Poly1305(key).decrypt(nonce, body, b"")
def hkdf(ikm, salt, info): return HKDF(hashes.SHA256(), 32, salt, info).derive(ikm)
def age_write(pks, text):
    assert len(text) < 65536; fk, nonce = seed("file key")[:16], seed("nonce")[:16]; h = "age-encryption.org/v1\n"
    for i, pk in enumerate(pks):
        enc, body = wrap(pk, fk, i); h += f"-> mlkem768x25519 {b64(enc)}\n{b64(body)}\n"
    h += "---"; mac = hmac.new(hkdf(fk, b"", b"header"), h.encode(), "sha256").digest()
    return (h + " " + b64(mac) + "\n").encode() + nonce + ChaCha20Poly1305(hkdf(fk, nonce, b"payload")).encrypt(bytes(11) + b"\1", text, b"")
def age_read(sk, blob):
    i = blob.index(b"\n--- ") + 1; j = blob.index(b"\n", i); head, mac, rest = blob[:i + 3], unb64(blob[i + 4:j].decode()), blob[j + 1:]
    for enc, body in re.findall(r"-> mlkem768x25519 (\S+)\n(\S+)\n", head.decode()):
        try: fk = unwrap(sk, unb64(enc), unb64(body))
        except Exception: continue
        if not hmac.compare_digest(mac, hmac.new(hkdf(fk, b"", b"header"), head, "sha256").digest()): raise Bad("mac")
        return ChaCha20Poly1305(hkdf(fk, rest[:16], b"payload")).decrypt(bytes(11) + b"\1", rest[16:], b"")
    raise Bad("no recipient")

# ================================================================ the examples
HOST, FLEET, AT = "sign.example.org", "f1e2d3c4-0000-4000-8000-000000000001", "2030-01-02T03:04:05Z"
NODES = ["0a0a0a0a-0000-4000-8000-000000000001", "0b0b0b0b-0000-4000-8000-000000000002"]; ORDER, APP = "c0c0c0c0-0000-4000-8000-000000000003", "a0a0a0a0-0000-4000-8000-000000000005"
ORDER2, VOL, REPO = "c1c1c1c1-0000-4000-8000-000000000006", "d0d0d0d0-0000-4000-8000-000000000007", "e0e0e0e0-0000-4000-8000-000000000008"
T = lambda kind, uid: {"kind": kind, "uid": uid}
def plan_start(step, on, history):
    """The flow `start` of contracts.md 8, and one other value for each field the digest covers."""
    app, held, ran, inst = T("Application", APP), {"history": history, "number": 5}, {"history": history, "number": 4}, "f0f0f0f0-0000-4000-8000-000000000009"
    runs, stop = {"kind": "starts", "instance": inst, "role": {"kind": "live"}, "epoch": held}, {"kind": "interrupts", "target": T("Instance", inst), "duration_s": 30, "people": False}
    reads = lambda what: {"kind": "reads", "target": T("Instance", inst), "what": what}
    steps = [step("prove", on(NODES[0]), {"kind": "instance.stop_proof", "instance": inst, "epoch": ran}, "reversible", [reads("stop")]),
        step("grant", {"kind": "kernel"}, {"kind": "grant_run_right", "subject": app, "expected_epoch": ran, "holder": NODES[0], "evidence": "stop"}, "reversible", [], needs=["prove"]),
        step("start", on(NODES[0]), {"kind": "instance.start", "instance": inst, "epoch": held, "quiet": False}, "reversible", [runs], observe={"kind": "instance.inspect", "instance": inst}),
        step("check", on(NODES[0]), {"kind": "check.inside", "instance": inst, "checks": [{"kind": "http", "port": 8080, "path": "/", "status": [200]}], "until_passed_s": 60}, "reversible", [reads("health")])]
    back = [{"step": step("stop", on(NODES[0]), {"kind": "instance.stop", "instance": inst, "epoch": held, "grace_s": 30}, "reversible", [stop]), "if_intended": "start"},
        {"step": step("release", {"kind": "kernel"}, {"kind": "release_run_right", "subject": app, "expected_epoch": held}, "reversible", [], needs=["stop"]), "if_intended": "grant"}]
    plan = {"format": "plan/v1", "fleet": FLEET, "changes": [{"kind": "invoke", "target": app, "expected": 7, "operation": "start", "input": {}}], "steps": steps, "back": back,
        "premises": [{"target": app, "revision": 7}, {"target": T("Node", NODES[0]), "revision": 2}], "effects": sorted([runs, reads("stop"), reads("health")], key=jcs), "risk": "light", "way_back": "exact", "ledger": [], "once": []}
    draft = {"entry_type": "opening", "subject": app, "content": {"side": "network_in"}, "until": AT, "says": "opening.new"}
    other = {"/fleet": NODES[1], "/changes/0/operation": "restart", "/changes/0/expected": 8, "/changes/0/input": {"a": 1}, "/risk": "noticeable", "/way_back": "compensating", "/effects": sorted([runs, reads("stop"), reads("health"), reads("more")], key=jcs),
        "/premises/0/revision": 8, "/premises/1/target/uid": NODES[1], "/back": back[:1], "/back/0/if_intended": "check", "/back/0/step/does/grace_s": 31, "/once": [{"node": NODES[0], "step": "start", "content": D("once-content", steps[2]["does"])}],
        "/ledger": [draft], "/steps/2/name": "begin", "/steps/2/target": on(NODES[1]), "/steps/2/does/quiet": True, "/steps/2/kind": "turning", "/steps/2/repeat": "read_first", "/steps/2/observe": {"kind": "instance.inspect", "instance": APP}, "/steps/2/in_use": True,
        "/steps/2/limit_s": 121, "/steps/2/patience_s": 601, "/steps/2/bounds": [{"field": "address", "allowed": {"kind": "one_of", "value": ["a"]}}], "/steps/2/needs": ["grant"], "/steps/2/proof": {"kind": "entry", "value": "node"}, "/steps/2/effects": []}
    drafts = {"/ledger/0/entry_type": "test", "/ledger/0/subject/uid": ORDER, "/ledger/0/content": {}, "/ledger/0/until": "2030-01-02T03:04:06Z", "/ledger/0/says": "opening.old"}
    def put(o, pointer, v):
        o = at = json.loads(json.dumps(o)); *way, last = [int(x) if x.isdigit() else x for x in pointer[1:].split("/")]
        for x in way: at = at[x]
        at[last] = v; return o
    signed = dict(plan, ledger=[draft])
    changed = [{"with": {p: v}, "plan_digest": D("plan", put(plan, p, v))} for p, v in other.items()] + [{"with": {"/ledger": [draft], p: v}, "plan_digest": D("plan", put(signed, p, v))} for p, v in drafts.items()]
    whole = [{k: v for k, v in draft.items() if k != "subject"}]   # concerns the whole fleet
    changed.append({"with": {"/ledger": whole}, "plan_digest": D("plan", dict(plan, ledger=whole))})
    assert len({D("plan", plan)} | {c["plan_digest"] for c in changed}) == len(changed) + 1
    return {"object": plan, "plan_digest": D("plan", plan), "changed": changed}

def build():
    X = {"note": "TEST KEYS ONLY. Every key comes from a public, fixed seed.", "host": HOST}
    code = bytes(range(32)); so, ss = hk(code, "opstend:code-open:v1"), hk(code, "opstend:code-sign:v1")
    codekey, node, ctl, cli = MlDsa(ss), MlDsa(seed("node a")), MlDsa(seed("controller")), MlDsa(seed("command line"))
    pks = {a: Passkey(a, "passkey " + a) for a in ("ES256", "EdDSA", "RS256")}; es = pks["ES256"]
    half = seed("half")
    X["canonical"] = []
    for t in ('{"b":2,"a":1}', '{ "z": [true, {"y": "x"}], "A": -5 }', '{"\\u20ac":"Euro","\\r":"CR","\\ud83d\\ude00":"smile","\\ufb33":"dalet","1":"one","\\u00f6":"oe"}', '{"text":"line\\nquote\\" slash\\/ bell\\u0007"}'):
        o = parse(t); X["canonical"].append({"input": t, "canonical": jcs(o), "digest_as_example": D("example", o)})
    X["canonical_refused"] = ['{"a":1,"a":1}', '{"a":1.0}', '{"a":null}', '{"a":1e3}', '{"a":9007199254740992}', '{"a":-0}', '{"a":"\\ud800"}']
    X["paper_code"] = {"secret_hex": code.hex(), "text": code_text(code), "last_six": code_text(code).replace(" ", "")[-6:], "half_1": code_text(half, 1), "half_2": code_text(bytes(a ^ b for a, b in zip(code, half)), 2),
        "open_seed_hex": so.hex(), "age_identity": identity(so), "age_recipient": recipient(so), "sign_seed_hex": ss.hex(), "sign_public": b64u(codekey.public), "sign_key_id": key_id(codekey)}
    X["keys"] = {"node": {"seed_hex": seed("node a").hex()}, "controller": {"seed_hex": seed("controller").hex()}, "command_line": {"seed_hex": seed("command line").hex()}}
    keys = {}
    for n, k, m in (("node", node, "node"), ("controller", ctl, "node"), ("command_line", cli, "command_line"), ("code", codekey, "code")):
        rec = {"method": m, "alg": k.alg, "public": b64u(k.public)}; keys[key_id(k)] = rec; X["keys"].setdefault(n, {}).update(rec, key_id=key_id(k))
    for a, k in pks.items():
        rec = {"method": "passkey", "alg": a, "public": b64u(k.public), "credential_id": b64u(k.cred), "rp_id": HOST}; keys[key_id(k)] = rec; X["keys"]["passkey_" + a] = dict(rec, key_id=key_id(k))
    def entry(no, previous, history, typ, subject, content, plan=None):
        body = {"salt": b64u(seed(f"salt {no} {history['counter']}")[:16]), "content": content}
        if subject: body["subject"] = subject
        h = {"format": "ledger/v1", "fleet": FLEET, "history": history, "no": no, "entry_type": typ, "body": D("ledger-body", body)}
        if previous: h["previous"] = previous
        if plan: h["plan"] = plan
        return {"signed": h, "body": body, "digest": D("ledger-entry", h), "signatures": []}
    pub = lambda k: {"key": key_id(k), **keys[key_id(k)]}
    e1 = entry(1, None, {"counter": 1}, "key", None, {"add": [dict(pub(k), person="alex") for k in pks.values()] + [dict(pub(cli), person="alex")], "code": {"open": recipient(so), "sign": b64u(codekey.public), "last_six": X["paper_code"]["last_six"]}})
    d = lambda e: bytes.fromhex(e["digest"][7:]); H1 = {"counter": 1, "digest": e1["digest"]}
    e1["signatures"] = [es.sign(d(e1), HOST), plain(codekey, "code", d(e1))]
    e2 = entry(2, e1["digest"], H1, "node", T("Node", NODES[0]), {"key": b64u(node.public), "site": "home", "role": "member", "deputies": []})
    e3 = entry(3, e2["digest"], H1, "opening", T("Application", APP), {"side": "network_in", "target": "internet"})
    e3["signatures"] = [pks["EdDSA"].sign(d(e3), HOST)]
    e4 = entry(4, e3["digest"], H1, "close", T("Application", APP), {"closes": 3}); e4["signatures"] = [pks["RS256"].sign(d(e4), HOST)]
    f4 = entry(4, e3["digest"], {"counter": 2}, "key", None, {"new_history": {"ends": [{"node": NODES[0], "no": 3, "digest": e3["digest"]}]}}); f4["signatures"] = [plain(codekey, "code", d(f4))]
    X["ledger"] = {"entries": [e1, e2, e3, e4], "fork": f4}
    content = [{"kind": "volume.delete", "volume": VOL}, {"kind": "repository.forget", "repository": REPO}]
    step = lambda name, target, does, kind, effects, **more: {"name": name, "target": target, "does": does, "kind": kind, "repeat": "safe", "in_use": False, "limit_s": 120, "patience_s": 600, "bounds": [], "needs": [], "effects": effects, **more}
    on = lambda node: {"kind": "node", "value": node}; deletes = {"kind": "deletes", "target": T("Volume", VOL), "final": True}
    plan = {"format": "plan/v1", "fleet": FLEET, "changes": [{"kind": "delete", "target": T("Application", APP), "expected": 7, "keep_data": False}], "back": [], "way_back": "none",
        "steps": [step("delete", on(NODES[0]), content[0], "turning", [deletes], proof={"kind": "once"}), step("forget", on(NODES[1]), content[1], "forward_only", [], proof={"kind": "once"})],
        "premises": [{"target": T("Application", APP), "revision": 7}], "effects": [deletes], "risk": "serious", "ledger": [], "once": [{"node": n, "step": s, "content": D("once-content", c)} for n, s, c in zip(NODES, ("delete", "forget"), content)]}
    X["plan"] = {"object": plan, "plan_digest": D("plan", plan)}
    X["plan_start"] = plan_start(step, on, H1)
    def signed(purpose, o, sigs): return {"purpose": purpose, "signed": o, "digest": D(purpose, o), "signatures": [f(raw(purpose, o)) for f in sigs]}
    X["approval"] = signed("approval", {"format": "approval/v1", "fleet": FLEET, "orders": [{"request": ORDER, "plan": X["plan"]["plan_digest"]}]}, [lambda g: es.sign(g, HOST)])
    once = {"format": "once-proof/v1", "fleet": FLEET, "history": H1, "orders": [{"request": ORDER, "plan": X["plan"]["plan_digest"]}], "grants": [{"node": n, "request": ORDER, "content": D("once-content", c), "value": b64u(seed("value " + n))} for n, c in zip(NODES, content)]}
    X["once_contents"] = content
    X["once_proof"] = signed("once-proof", once, [lambda g: es.sign(g, HOST)]); X["once_proof_command_line"] = signed("once-proof", once, [lambda g: plain(cli, "command_line", g)])
    close2 = {"closes": 2, "dead": False}; plan2 = dict(plan, ledger=[{"entry_type": "close", "subject": T("Node", NODES[0]), "content": close2, "says": "node.closes"}]); pd2 = D("plan", plan2)
    e5 = entry(5, e4["digest"], H1, "close", T("Node", NODES[0]), close2, pd2)
    once2 = dict(once, orders=[{"request": ORDER2, "plan": pd2}], grants=[dict(x, request=ORDER2, value=b64u(seed("value 2 " + x["node"]))) for x in once["grants"]]); od2 = D("once-proof", once2)
    X["joint"] = {"plan": plan2, "plan_digest": pd2, "entry": e5, "once_proof": {"purpose": "once-proof", "signed": once2, "digest": od2}, "signed_digest": D("joint", {"ledger": e5["digest"], "once": od2}),
        "signature": both(lambda g: es.sign(g, HOST), e5["digest"], od2), "signature_command_line": both(lambda g: plain(cli, "command_line", g), e5["digest"], od2)}
    no = {"format": "node-order/v1", "fleet": FLEET, "term": {"history": H1, "number": 5}, "order": ORDER, "plan_digest": X["plan"]["plan_digest"], "flow": "remove", "version": 1, "node": NODES[0], "deadline": "2030-01-02T04:04:05Z", "proofs": [{"kind": "once", "value": ORDER}], "steps": [{"name": "delete", "direction": "forward", "does": content[0], "bounds": [], "effects": plan["effects"]}]}
    X["node_order"] = signed("node-order", no, [lambda g: plain(ctl, "node", g)])
    X["receipt"] = signed("receipt", {"format": "receipt/v1", "fleet": FLEET, "node": NODES[0], "key": {"order": ORDER, "direction": "forward", "step": "delete", "attempt": 0}, "seq": 3, "begun": True, "result": {"kind": "ok", "value": {"kind": "none"}}, "content": D("once-content", content[0]), "started_at": AT, "ended_at": "2030-01-02T03:04:07Z", "boot_id": "5e5e5e5e-0000-4000-8000-000000000004"}, [lambda g: plain(node, "node", g)])
    kf = signed("key-file", {"format": "keys/v1", "fleet": FLEET, "repository": REPO, "source": APP, "key": b64u(seed("K")), "made_at": AT}, [lambda g: plain(node, "node", g)])
    text = jcs({k: kf[k] for k in ("signed", "signatures")}); X["key_file"] = {"plaintext": text, "restic_takes": "signed.key"}
    lines = [jcs(x) for x in ({"format": "snapshot/v1", "fleet": FLEET, "history": H1, "position": 812, "made_at": AT}, {"kind": "object", "data": {"kind": "Application", "uid": APP, "revision": 7}}, {"kind": "ledger", "data": {k: e3[k] for k in ("signed", "body", "signatures")}})]
    head = "".join(l + "\n" for l in lines); X["snapshot"] = {"text": head + jcs({"end": len(lines), "digest": "sha384:" + hashlib.sha384(head.encode()).hexdigest()}) + "\n"}
    man = signed("start-package", {"format": "start/v1", "fleet": FLEET, "history": H1, "number": 41, "made_at": AT, "files": [{"name": "kernel.jsonl", "size_bytes": len(X["snapshot"]["text"].encode()), "digest": "sha384:" + hashlib.sha384(X["snapshot"]["text"].encode()).hexdigest()}]}, [lambda g: plain(ctl, "node", g)]); X["start_manifest"] = man
    return X, keys, pks, codekey, so, text

def verify(X, keys, pks, codekey):
    g = lambda s: bytes.fromhex(s[7:]); n = 0
    def ok(x, why): 
        nonlocal n; n += 1
        if not x: raise SystemExit("FAILED: " + why)
    for c in X["canonical"]: ok(jcs(parse(c["input"])) == c["canonical"], "canonical")
    for c in X["canonical_refused"]:
        try: parse(c); ok(False, "not refused " + c)
        except Bad: n += 1
    chain = X["ledger"]["entries"]
    for a, b in zip([None] + chain, chain):
        ok(D("ledger-entry", b["signed"]) == b["digest"] and D("ledger-body", b["body"]) == b["signed"]["body"], "entry")
        ok(b["signed"].get("previous") == (a and a["digest"]), "chain")
    for e in chain + [X["ledger"]["fork"]]:
        for s in e["signatures"]: ok(check("ledger-entry", g(e["digest"]), s, keys) is None, "signature of an entry")
    for k in ("approval", "once_proof", "once_proof_command_line", "node_order", "receipt", "start_manifest"):
        o = X[k]; ok(D(o["purpose"], o["signed"]) == o["digest"], k)
        for s in o["signatures"]: ok(check(o["purpose"], g(o["digest"]), s, keys) is None, k)
    d, es = g(chain[2]["digest"]), pks["ES256"]
    for want, s in {"origin": es.sign(d, HOST, origin="https://opstend.example.org"), "rp_id": es.sign(d, "example.org", origin="https://" + HOST), "user not verified": es.sign(d, HOST, flags=1), "user not present": es.sign(d, HOST, flags=4),
            "crossOrigin": es.sign(d, HOST, cross=True), "type": es.sign(d, HOST, typ="webauthn.create"), "challenge": es.sign(raw("approval", chain[2]["signed"]), HOST), "backup flags": es.sign(d, HOST, flags=0x15)}.items():
        ok(check("ledger-entry", d, s, keys) == want, "must be refused: " + want)
    s = copy.deepcopy(chain[2]["signatures"][0]); s["alg"] = "ES256"; ok(check("ledger-entry", d, s, keys) == "alg", "alg")
    s = es.sign(d, HOST); ok(check("ledger-entry", d, dict(s, value=b64u(unb64u(s["value"])[:-1] + b"\0")), keys) == "value", "value")
    j = X["joint"]; ed, od, other = j["entry"]["digest"], j["once_proof"]["digest"], X["once_proof"]["digest"]
    ok(j["entry"]["signed"]["previous"] == chain[3]["digest"] and D("ledger-entry", j["entry"]["signed"]) == ed and D("once-proof", j["once_proof"]["signed"]) == od, "joint: halves")
    ok(j["entry"]["signed"]["plan"] == j["plan_digest"] == j["once_proof"]["signed"]["orders"][0]["plan"] == D("plan", j["plan"]), "joint: plan")
    for s in (j["signature"], j["signature_command_line"]):
        ok(check("ledger-entry", g(ed), s, keys) is None and check("once-proof", g(od), s, keys) is None, "joint")
        ok(check("once-proof", g(other), s, keys) == "joint", "proof of another confirmation")
        ok(check("ledger-entry", d, s, keys) == "joint", "entry of another confirmation")
        ok(check("approval", g(od), s, keys) == "joint", "joint for another purpose")
        ok(check("once-proof", g(other), dict(s, joint=dict(s["joint"], once=other)), keys) in ("challenge", "value"), "joint changed")
        ok(check("once-proof", g(od), {k: v for k, v in s.items() if k != "joint"}, keys) in ("challenge", "value"), "joint removed")
    ok(check("once-proof", g(od), X["once_proof"]["signatures"][0], keys) == "challenge", "old signature on a new proof")
    p = X["paper_code"]; sec = bytes.fromhex(p["secret_hex"])
    for t in (p["text"], p["text"].lower().replace(" ", "-")): ok(code_read(t) == (0, sec), "code")
    (a, h1), (b, h2) = code_read(p["half_1"]), code_read(p["half_2"]); ok((a, b) == (1, 2) and bytes(x ^ y for x, y in zip(h1, h2)) == sec, "halves")
    t = p["text"].replace(" ", "")
    for i in range(8, 67):
        for c in "QPZ":
            if t[i] != c:
                try: code_read(t[:i] + c + t[i + 1:]); ok(False, "typing error not noticed")
                except Bad: n += 1
    return n

if __name__ == "__main__":
    X, keys, pks, codekey, so, text = build(); n = verify(X, keys, pks, codekey); path = HERE + "/examples.json"; agep = HERE + "/keys-example.age"
    if "--check" in sys.argv:
        old = json.load(open(path)); assert old == X, "differs"; n += 1
    else:
        json.dump(X, open(path, "w"), indent=1, ensure_ascii=False, sort_keys=True)
        open(agep, "wb").write(age_write([xwing(so)[2], xwing(seed("seal key node a"))[2]], text.encode()))
    blob = open(agep, "rb").read()
    for sk in (so, seed("seal key node a")): assert age_read(sk, blob).decode() == text; n += 1
    try: age_read(seed("other"), blob); raise SystemExit("a foreign key opens it")
    except Bad: n += 1
    if "--age" in sys.argv:   # counter-check against the published age specification
        t = open(sys.argv[sys.argv.index("--age") + 1]).read(); low = re.search(r"AGE-SECRET-KEY-PQ-1(\w+)", t).group(1).lower()
        sk = from5([CH.index(c) for c in low[:-6]], 32); assert recipient(sk) == re.search(r"age1pq1\w+", t).group(0); assert identity(sk) in t; n += 2
        enc, body = re.search(r"-> mlkem768x25519 (\S+)\n\s+(\S+)", t).groups(); print("file key of the age example:", unwrap(sk, unb64(enc), unb64(body)).hex()); n += 1
    print(n, "checks passed")
