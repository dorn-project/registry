"""Read the sequence from a pinned signature even if package inputs changed."""

import base64
import json
import subprocess
import sys
from pathlib import Path


def decode(value, length):
    raw = base64.b64decode(value, validate=True)
    if len(raw) != length or base64.b64encode(raw).decode("ascii") != value:
        raise ValueError("noncanonical Ed25519 encoding")
    return raw


def signed_sequence(manifest_path, signatures_path, registry, scratch, pins):
    if any(path.is_symlink() or not path.is_file() for path in (manifest_path, signatures_path)):
        return
    manifest_bytes = manifest_path.read_bytes()
    try:
        manifest = json.loads(manifest_bytes)
        envelope = json.loads(signatures_path.read_bytes())
        schema = manifest["schema"]
        sequence = manifest["sequence"]
        if (manifest["registry"] != registry or type(schema) is not int
                or schema != envelope["schema"] or type(sequence) is not int
                or not 1 <= sequence < (1 << 53)):
            return
        signatures = [decode(signature, 64) for signature in envelope["signatures"]]
    except (KeyError, TypeError, ValueError):
        return

    message = scratch / "message"
    message.write_bytes(f"dorn-git-registry-v{schema} manifest\0".encode("ascii") + manifest_bytes)
    key = scratch / "key.der"
    signature = scratch / "signature"
    for pin in pins:
        encoded = pin.read_text().rstrip("\r\n")
        if not encoded.startswith("ed25519:"):
            raise ValueError(f"{pin}: expected an Ed25519 pin")
        # SubjectPublicKeyInfo prefix for a raw Ed25519 public key.
        key.write_bytes(bytes.fromhex("302a300506032b6570032100") + decode(encoded[8:], 32))
        for raw in signatures:
            signature.write_bytes(raw)
            result = subprocess.run(
                ["openssl", "pkeyutl", "-verify", "-pubin", "-keyform", "DER", "-inkey", key,
                 "-rawin", "-in", message, "-sigfile", signature],
                stdout=subprocess.DEVNULL,
                stderr=subprocess.PIPE,
                check=False,
            )
            if result.returncode == 0:
                return sequence
            if result.returncode != 1 or result.stderr:
                sys.exit(result.stderr.decode(errors="replace") or "Ed25519 verification failed")


if __name__ == "__main__":
    manifest, signatures, registry, scratch, *trust_args = sys.argv[1:]
    sequence = signed_sequence(
        Path(manifest), Path(signatures), registry, Path(scratch), map(Path, trust_args[1::2])
    )
    if sequence is not None:
        print(sequence)
