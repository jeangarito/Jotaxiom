"""Prints a new VAPID key pair for Web Push (put both lines in .env). Run once: python -m narrative_alerts.vapid"""
import base64
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import ec


def b64(b): return base64.urlsafe_b64encode(b).rstrip(b'=').decode()


if __name__ == '__main__':
    k = ec.generate_private_key(ec.SECP256R1())
    priv = k.private_numbers().private_value.to_bytes(32, 'big')
    pub = k.public_key().public_bytes(serialization.Encoding.X962, serialization.PublicFormat.UncompressedPoint)
    print(f'VAPID_PUBLIC_KEY={b64(pub)}\nVAPID_PRIVATE_KEY={b64(priv)}')
