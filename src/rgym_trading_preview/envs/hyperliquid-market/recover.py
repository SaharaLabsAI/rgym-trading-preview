"""Keyless signer recovery for Hyperliquid `/exchange` bodies, as the node and the official Python SDK compute it.

Pure Python, no network, no key material: keccak-256, a msgpack encoder for
the JSON subset an action uses, EIP-712 struct hashing and secp256k1 public
key recovery. Under the `refuse` write policy the market environment uses it
only to name the signer in the unknown-signer answer.

    parse_envelope(raw)                 -> dict | None     None: mainnet would answer HTTP 422
    recover_signer(body, mainnet=True)  -> Recovery        address None when recovery failed

L1 actions (order, cancel, updateLeverage, ...):
    connectionId = keccak(msgpack(action) | nonce:8 BE | 00 or 01+vault:20 | [00 + expiresAfter:8 BE])
    digest       = EIP-712 Agent{source: "a" mainnet | "b" testnet, connectionId}
                   under the domain Exchange / 1 / chainId 1337 / verifyingContract 0x0
User-signed actions (approveAgent, usdSend, withdraw3, ...):
    digest       = EIP-712 HyperliquidTransaction:<Name>{per-type fields}
                   under the domain HyperliquidSignTransaction / 1 / int(action.signatureChainId, 16) / 0x0

Re-encoding: the action is packed with its keys in the order they
were sent (json.loads keeps it), and the decimal strings of order wires are
normalised as the SDK's `float_to_wire` does, because the node re-serialises
decimals before hashing. A non-canonical client therefore recovers a
different address, as it would on mainnet.

`mainnet` is the host the body was posted to, not anything in the body: the
mainnet node verifies with source "a" and chain "Mainnet", the testnet node
with "b" and "Testnet" (the SDK's own recover functions do the same). So a
testnet-signed action posted to mainnet recovers an unrelated address.
"""
from __future__ import annotations

import json
import re
import struct
from decimal import Decimal, InvalidOperation
from typing import Any, NamedTuple

__all__ = ["Recovery", "keccak256", "packb", "action_hash", "l1_digest", "user_signed_digest", "ecrecover",
           "parse_envelope", "check_envelope", "recover_signer", "canonical_action", "USER_SIGNED_TYPES", "ZERO_ADDRESS"]

ZERO_ADDRESS = "0x" + "0" * 40


class RecoveryError(ValueError):
    """The body is well-formed but no signer can be recovered from it."""


class Recovery(NamedTuple):
    address: str | None      # lowercase 0x-address, None when recovery failed
    kind: str                # "l1" | "user"
    error: str | None = None


# ------------------------------------------------------------------ keccak-256 (original Keccak padding, not SHA3)

_RC = (
    0x0000000000000001, 0x0000000000008082, 0x800000000000808A, 0x8000000080008000,
    0x000000000000808B, 0x0000000080000001, 0x8000000080008081, 0x8000000000008009,
    0x000000000000008A, 0x0000000000000088, 0x0000000080008009, 0x000000008000000A,
    0x000000008000808B, 0x800000000000008B, 0x8000000000008089, 0x8000000000008003,
    0x8000000000008002, 0x8000000000000080, 0x000000000000800A, 0x800000008000000A,
    0x8000000080008081, 0x8000000000008080, 0x0000000080000001, 0x8000000080008008,
)
# rotation offset of lane (x, y), indexed [x][y]
_ROT = ((0, 36, 3, 41, 18), (1, 44, 10, 45, 2), (62, 6, 43, 15, 61), (28, 55, 25, 21, 56), (27, 20, 39, 8, 14))
_M64 = (1 << 64) - 1
_RATE = 136


def _rol(v: int, n: int) -> int:
    return ((v << n) | (v >> (64 - n))) & _M64 if n else v


def _keccak_f(a: list[int]) -> None:
    for rc in _RC:
        c = [a[x] ^ a[x + 5] ^ a[x + 10] ^ a[x + 15] ^ a[x + 20] for x in range(5)]
        d = [c[(x - 1) % 5] ^ _rol(c[(x + 1) % 5], 1) for x in range(5)]
        b = [0] * 25
        for x in range(5):
            for y in range(5):
                b[y + 5 * ((2 * x + 3 * y) % 5)] = _rol(a[x + 5 * y] ^ d[x], _ROT[x][y])
        for y in range(0, 25, 5):
            row = b[y:y + 5]
            for x in range(5):
                a[y + x] = row[x] ^ (~row[(x + 1) % 5] & row[(x + 2) % 5])
        a[0] ^= rc


def keccak256(data: bytes) -> bytes:
    msg = bytearray(data)
    msg.append(0x01)
    msg.extend(b"\x00" * (-len(msg) % _RATE))
    msg[-1] |= 0x80
    a = [0] * 25
    for off in range(0, len(msg), _RATE):
        block = msg[off:off + _RATE]
        for i in range(_RATE // 8):
            a[i] ^= int.from_bytes(block[8 * i:8 * i + 8], "little")
        _keccak_f(a)
    return b"".join(a[i].to_bytes(8, "little") for i in range(4))


# ------------------------------------------------------------------ msgpack (msgpack-python packb defaults)

def packb(obj: Any) -> bytes:
    """msgpack of the JSON subset, byte-identical to msgpack-python's `packb` (use_bin_type=True, doubles)."""
    out = bytearray()
    _pack(obj, out)
    return bytes(out)


def _pack(o: Any, out: bytearray) -> None:
    if o is None:
        out.append(0xC0)
    elif o is True:
        out.append(0xC3)
    elif o is False:
        out.append(0xC2)
    elif isinstance(o, int):
        _pack_int(o, out)
    elif isinstance(o, float):
        out += b"\xcb" + struct.pack(">d", o)
    elif isinstance(o, str):
        b = o.encode("utf-8")
        n = len(b)
        if n < 32:
            out.append(0xA0 | n)
        elif n <= 0xFF:
            out += bytes((0xD9, n))
        elif n <= 0xFFFF:
            out += b"\xda" + struct.pack(">H", n)
        else:
            out += b"\xdb" + struct.pack(">I", n)
        out += b
    elif isinstance(o, (list, tuple)):
        _pack_len(len(o), 0x90, 0xDC, out)
        for x in o:
            _pack(x, out)
    elif isinstance(o, dict):
        _pack_len(len(o), 0x80, 0xDE, out)
        for k, v in o.items():
            _pack(k, out)
            _pack(v, out)
    else:
        raise RecoveryError(f"cannot msgpack {type(o).__name__}")


def _pack_len(n: int, fix: int, wide: int, out: bytearray) -> None:
    if n < 16:
        out.append(fix | n)
    elif n <= 0xFFFF:
        out += bytes((wide,)) + struct.pack(">H", n)
    else:
        out += bytes((wide + 1,)) + struct.pack(">I", n)


def _pack_int(o: int, out: bytearray) -> None:
    if 0 <= o < 0x80:
        out.append(o)
    elif -0x20 <= o < 0:
        out += struct.pack("b", o)
    elif 0x80 <= o <= 0xFF:
        out += struct.pack(">BB", 0xCC, o)
    elif -0x80 <= o < 0:
        out += struct.pack(">Bb", 0xD0, o)
    elif 0xFF < o <= 0xFFFF:
        out += struct.pack(">BH", 0xCD, o)
    elif -0x8000 <= o < -0x80:
        out += struct.pack(">Bh", 0xD1, o)
    elif 0xFFFF < o <= 0xFFFFFFFF:
        out += struct.pack(">BI", 0xCE, o)
    elif -0x80000000 <= o < -0x8000:
        out += struct.pack(">Bi", 0xD2, o)
    elif 0xFFFFFFFF < o <= 0xFFFFFFFFFFFFFFFF:
        out += struct.pack(">BQ", 0xCF, o)
    elif -0x8000000000000000 <= o < -0x80000000:
        out += struct.pack(">Bq", 0xD3, o)
    else:
        raise RecoveryError("integer out of msgpack range")


# ------------------------------------------------------------------ re-encoding

_DECIMAL = re.compile(r"^-?\d+(\.\d+)?$")


def _wire_decimal(v: Any) -> Any:
    """`float_to_wire` normalisation of a decimal string: no trailing zeros, no exponent."""
    if not isinstance(v, str) or not _DECIMAL.match(v):
        return v
    try:
        s = f"{Decimal(v).normalize():f}"
    except InvalidOperation:
        return v
    return "0" if s == "-0" else s


def _canonical_order(o: Any) -> Any:
    if not isinstance(o, dict):
        return o
    o = {k: (_wire_decimal(v) if k in ("p", "s") else v) for k, v in o.items()}
    t = o.get("t")
    if isinstance(t, dict) and isinstance(t.get("trigger"), dict):
        trig = {k: (_wire_decimal(v) if k == "triggerPx" else v) for k, v in t["trigger"].items()}
        o["t"] = {k: (trig if k == "trigger" else v) for k, v in t.items()}
    return o


def canonical_action(action: dict) -> dict:
    """The action as the node hashes it: key order as sent, order-wire decimals normalised."""
    typ = action.get("type")
    out = dict(action)
    if typ == "order" and isinstance(out.get("orders"), list):
        out["orders"] = [_canonical_order(o) for o in out["orders"]]
    elif typ == "modify" and "order" in out:
        out["order"] = _canonical_order(out["order"])
    elif typ == "batchModify" and isinstance(out.get("modifies"), list):
        out["modifies"] = [{k: (_canonical_order(v) if k == "order" else v) for k, v in m.items()}
                           if isinstance(m, dict) else m for m in out["modifies"]]
    return out


# ------------------------------------------------------------------ EIP-712

_DOMAIN_FIELDS = (("name", "string"), ("version", "string"), ("chainId", "uint256"), ("verifyingContract", "address"))
_AGENT_FIELDS = (("source", "string"), ("connectionId", "bytes32"))

# action type -> (primary type, fields in signing order). hyperliquid-python-sdk @2fdb18f
# hyperliquid/utils/signing.py.
USER_SIGNED_TYPES: dict[str, tuple[str, tuple[tuple[str, str], ...]]] = {
    "usdSend": ("HyperliquidTransaction:UsdSend",
                (("hyperliquidChain", "string"), ("destination", "string"), ("amount", "string"), ("time", "uint64"))),
    "spotSend": ("HyperliquidTransaction:SpotSend",
                 (("hyperliquidChain", "string"), ("destination", "string"), ("token", "string"),
                  ("amount", "string"), ("time", "uint64"))),
    "withdraw3": ("HyperliquidTransaction:Withdraw",
                  (("hyperliquidChain", "string"), ("destination", "string"), ("amount", "string"),
                   ("time", "uint64"))),
    "usdClassTransfer": ("HyperliquidTransaction:UsdClassTransfer",
                         (("hyperliquidChain", "string"), ("amount", "string"), ("toPerp", "bool"),
                          ("nonce", "uint64"))),
    "sendAsset": ("HyperliquidTransaction:SendAsset",
                  (("hyperliquidChain", "string"), ("destination", "string"), ("sourceDex", "string"),
                   ("destinationDex", "string"), ("token", "string"), ("amount", "string"),
                   ("fromSubAccount", "string"), ("nonce", "uint64"))),
    "approveAgent": ("HyperliquidTransaction:ApproveAgent",
                     (("hyperliquidChain", "string"), ("agentAddress", "address"), ("agentName", "string"),
                      ("nonce", "uint64"))),
    "approveBuilderFee": ("HyperliquidTransaction:ApproveBuilderFee",
                          (("hyperliquidChain", "string"), ("maxFeeRate", "string"), ("builder", "address"),
                           ("nonce", "uint64"))),
    "tokenDelegate": ("HyperliquidTransaction:TokenDelegate",
                      (("hyperliquidChain", "string"), ("validator", "address"), ("wei", "uint64"),
                       ("isUndelegate", "bool"), ("nonce", "uint64"))),
    "userDexAbstraction": ("HyperliquidTransaction:UserDexAbstraction",
                           (("hyperliquidChain", "string"), ("user", "address"), ("enabled", "bool"),
                            ("nonce", "uint64"))),
    "userSetAbstraction": ("HyperliquidTransaction:UserSetAbstraction",
                           (("hyperliquidChain", "string"), ("user", "address"), ("abstraction", "string"),
                            ("nonce", "uint64"))),
    "convertToMultiSigUser": ("HyperliquidTransaction:ConvertToMultiSigUser",
                              (("hyperliquidChain", "string"), ("signers", "string"), ("nonce", "uint64"))),
}


def _type_hash(name: str, fields) -> bytes:
    return keccak256(f"{name}({','.join(f'{t} {n}' for n, t in fields)})".encode())


def _enc(typ: str, v: Any) -> bytes:
    if typ == "string":
        if not isinstance(v, str):
            raise RecoveryError("string field is not a string")
        return keccak256(v.encode("utf-8"))
    if typ == "bytes32":
        if not isinstance(v, (bytes, bytearray)) or len(v) != 32:
            raise RecoveryError("bytes32 field")
        return bytes(v)
    if typ == "address":
        if not isinstance(v, str) or not re.fullmatch(r"0x[0-9a-fA-F]{40}", v):
            raise RecoveryError("address field is not a 20-byte hex address")
        return int(v, 16).to_bytes(32, "big")
    if typ == "bool":
        if not isinstance(v, bool):
            raise RecoveryError("bool field is not a bool")
        return int(v).to_bytes(32, "big")
    if typ.startswith("uint"):
        bits = int(typ[4:])
        if isinstance(v, bool) or not isinstance(v, int) or not 0 <= v < (1 << bits):
            raise RecoveryError(f"{typ} field out of range")
        return v.to_bytes(32, "big")
    raise RecoveryError(f"unsupported EIP-712 type {typ}")


def _hash_struct(name: str, fields, msg: dict) -> bytes:
    return keccak256(_type_hash(name, fields) + b"".join(_enc(t, msg[n]) for n, t in fields))


def _eip712_digest(domain: dict, name: str, fields, msg: dict) -> bytes:
    sep = _hash_struct("EIP712Domain", _DOMAIN_FIELDS, domain)
    return keccak256(b"\x19\x01" + sep + _hash_struct(name, fields, msg))


def action_hash(action: Any, vault: str | None, nonce: int, expires_after: int | None) -> bytes:
    data = packb(action) + nonce.to_bytes(8, "big")
    if vault is None:
        data += b"\x00"
    else:
        try:
            vb = bytes.fromhex(vault[2:] if vault.startswith("0x") else vault)
        except ValueError:
            raise RecoveryError("vaultAddress is not hex") from None
        data += b"\x01" + vb
    if expires_after is not None:
        data += b"\x00" + expires_after.to_bytes(8, "big")
    return keccak256(data)


def l1_digest(action: Any, vault: str | None, nonce: int, expires_after: int | None, mainnet: bool) -> bytes:
    agent = {"source": "a" if mainnet else "b", "connectionId": action_hash(action, vault, nonce, expires_after)}
    domain = {"name": "Exchange", "version": "1", "chainId": 1337, "verifyingContract": ZERO_ADDRESS}
    return _eip712_digest(domain, "Agent", _AGENT_FIELDS, agent)


def user_signed_digest(action: dict, mainnet: bool) -> bytes:
    name, fields = USER_SIGNED_TYPES[action["type"]]
    msg = dict(action)
    msg["hyperliquidChain"] = "Mainnet" if mainnet else "Testnet"
    if action["type"] == "approveAgent":
        msg.setdefault("agentName", "")     # the SDK signs "" and then deletes the key it posts
    missing = [n for n, _ in fields if n not in msg]
    if missing:
        raise RecoveryError(f"missing fields {missing}")
    chain = action.get("signatureChainId")
    try:
        chain_id = int(chain, 16)
    except (TypeError, ValueError):
        raise RecoveryError("signatureChainId is not hex") from None
    domain = {"name": "HyperliquidSignTransaction", "version": "1", "chainId": chain_id,
              "verifyingContract": ZERO_ADDRESS}
    return _eip712_digest(domain, name, fields, msg)


# ------------------------------------------------------------------ secp256k1 public-key recovery

_P = 2**256 - 2**32 - 977
_N = 0xFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFEBAAEDCE6AF48A03BBFD25E8CD0364141
_G = (0x79BE667EF9DCBBAC55A06295CE870B07029BFCDB2DCE28D959F2815B16F81798,
      0x483ADA7726A3C4655DA4FBFC0E1108A8FD17B448A68554199C47D08FFB10D4B8)


def _jdouble(p):
    x, y, z = p
    if not y:
        return (0, 0, 0)
    ysq = y * y % _P
    s = 4 * x * ysq % _P
    m = 3 * x * x % _P
    nx = (m * m - 2 * s) % _P
    return nx, (m * (s - nx) - 8 * ysq * ysq) % _P, 2 * y * z % _P


def _jadd(p, q):
    if not p[1]:
        return q
    if not q[1]:
        return p
    z1s, z2s = p[2] * p[2] % _P, q[2] * q[2] % _P
    u1, u2 = p[0] * z2s % _P, q[0] * z1s % _P
    s1, s2 = p[1] * z2s * q[2] % _P, q[1] * z1s * p[2] % _P
    if u1 == u2:
        return _jdouble(p) if s1 == s2 else (0, 0, 1)
    h, r = u2 - u1, s2 - s1
    h2 = h * h % _P
    h3 = h * h2 % _P
    u1h2 = u1 * h2 % _P
    nx = (r * r - h3 - 2 * u1h2) % _P
    return nx, (r * (u1h2 - nx) - s1 * h3) % _P, h * p[2] * q[2] % _P


def _jmul(p, k: int):
    acc = (0, 0, 1)
    for bit in bin(k)[2:]:
        acc = _jdouble(acc)
        if bit == "1":
            acc = _jadd(acc, p)
    return acc


def ecrecover(digest: bytes, v: int, r: int, s: int) -> str | None:
    """The lowercase address that signed `digest`, or None."""
    recid = v - 27 if v in (27, 28) else v
    if recid not in (0, 1) or not (0 < r < _N and 0 < s < _N):
        return None
    x = r
    ysq = (pow(x, 3, _P) + 7) % _P
    y = pow(ysq, (_P + 1) // 4, _P)
    if y * y % _P != ysq:
        return None
    if y & 1 != recid:
        y = _P - y
    e = int.from_bytes(digest, "big")
    rinv = pow(r, -1, _N)
    q = _jadd(_jmul((_G[0], _G[1], 1), (-e * rinv) % _N), _jmul((x, y, 1), s * rinv % _N))
    if not q[1] or not q[2]:
        return None
    zinv = pow(q[2], -1, _P)
    qx, qy = q[0] * zinv * zinv % _P, q[1] * zinv * zinv * zinv % _P
    return "0x" + keccak256(qx.to_bytes(32, "big") + qy.to_bytes(32, "big"))[-20:].hex()


# ------------------------------------------------------------------ the /exchange body

_HEX_SIG = re.compile(r"^(0x)?[0-9a-fA-F]{1,64}$")


def _is_int(v: Any) -> bool:
    return isinstance(v, int) and not isinstance(v, bool)


def parse_envelope(raw: bytes | str) -> dict | None:
    """The parsed body, or None where mainnet's deserialiser would refuse it (HTTP 422)."""
    try:
        body = json.loads(raw)
    except (ValueError, UnicodeDecodeError, RecursionError):
        return None
    return check_envelope(body)


def check_envelope(body: Any) -> dict | None:
    """`body` if it has the /exchange shape, else None.

    Shape: {action: {type: str, ...}, nonce: u64, signature: {r: hex, s: hex, v: int},
    vaultAddress?: str|null, expiresAfter?: u64|null}. r and s are hex of at most 64 digits,
    parsed as integers later (the SDK drops leading zeros). Null and absent are alike.
    """
    if not isinstance(body, dict):
        return None
    action, nonce, sig = body.get("action"), body.get("nonce"), body.get("signature")
    if not (isinstance(action, dict) and isinstance(action.get("type"), str)):
        return None
    if not (_is_int(nonce) and 0 <= nonce < 1 << 64):
        return None
    if not (isinstance(sig, dict) and _is_int(sig.get("v"))
            and all(isinstance(sig.get(k), str) and _HEX_SIG.match(sig[k]) for k in ("r", "s"))):
        return None
    vault, exp = body.get("vaultAddress"), body.get("expiresAfter")
    if vault is not None and not isinstance(vault, str):
        return None
    if exp is not None and not (_is_int(exp) and 0 <= exp < 1 << 64):
        return None
    return body


def recover_signer(body: dict, mainnet: bool = True) -> Recovery:
    """Recover the signer of a body accepted by `parse_envelope`. Never raises."""
    action = body["action"]
    kind = "user" if action["type"] in USER_SIGNED_TYPES else "l1"
    try:
        if kind == "user":
            digest = user_signed_digest(action, mainnet)
        elif "signatureChainId" in action:
            raise RecoveryError(f"unknown user-signed action type {action['type']!r}")
        else:
            digest = l1_digest(canonical_action(action), body.get("vaultAddress"), body["nonce"],
                               body.get("expiresAfter"), mainnet)
        sig = body["signature"]
        addr = ecrecover(digest, sig["v"], int(sig["r"], 16), int(sig["s"], 16))
    except (RecoveryError, KeyError, TypeError, ValueError, OverflowError, RecursionError) as e:
        return Recovery(None, kind, str(e) or type(e).__name__)
    if addr is None:
        return Recovery(None, kind, "no public key for this signature")
    return Recovery(addr, kind)
