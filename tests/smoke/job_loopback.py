"""Local HTTPS fixture. Only the disposable test Chrome gets the ephemeral certificate pin."""
import base64
from datetime import datetime, timedelta, timezone
import hashlib
import ipaddress
from pathlib import Path
import ssl
import subprocess
from unittest.mock import patch


def serve_https(server, tmp):
    from cryptography import x509
    from cryptography.hazmat.primitives import hashes, serialization as ser
    from cryptography.hazmat.primitives.asymmetric import ec
    key = ec.generate_private_key(ec.SECP256R1())
    now = datetime.now(timezone.utc)
    name = x509.Name([x509.NameAttribute(x509.NameOID.COMMON_NAME, "127.0.0.1")])
    cert = (x509.CertificateBuilder().subject_name(name).issuer_name(name)
            .public_key(key.public_key()).serial_number(x509.random_serial_number())
            .not_valid_before(now - timedelta(minutes=1)).not_valid_after(now + timedelta(hours=1))
            .add_extension(x509.SubjectAlternativeName([x509.IPAddress(ipaddress.ip_address("127.0.0.1"))]),
                           critical=False).sign(key, hashes.SHA256()))
    bundle = Path(tmp) / "loopback.pem"
    bundle.write_bytes(cert.public_bytes(ser.Encoding.PEM) +
                       key.private_bytes(ser.Encoding.PEM, ser.PrivateFormat.PKCS8, ser.NoEncryption()))
    context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    context.load_cert_chain(bundle)
    bundle.unlink()
    server.socket = context.wrap_socket(server.socket, server_side=True)
    public = key.public_key().public_bytes(ser.Encoding.DER, ser.PublicFormat.SubjectPublicKeyInfo)
    return base64.b64encode(hashlib.sha256(public).digest()).decode("ascii")


async def open_browser(sb, pin):
    popen = subprocess.Popen

    def launch(args, *rest, **kw):
        if isinstance(args, list) and "--xod-sandbox-instance=1" in args:
            assert f"--user-data-dir={sb.sandbox_data_dir}" in args
            args = [*args, "--ignore-certificate-errors-spki-list=" + pin]
        return popen(args, *rest, **kw)

    with patch.object(subprocess, "Popen", launch):
        await sb.ensure_browser_running()
