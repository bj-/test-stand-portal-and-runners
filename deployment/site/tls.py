"""Renew the reverse proxy leaf certificate using an existing, external CA."""

import ipaddress
import os
from pathlib import Path
import re
import subprocess
import tempfile


def san_list(names):
    if not isinstance(names, list) or not names:
        raise ValueError("TLS config needs at least one certificate name")
    values = []
    for name in names:
        if not isinstance(name, str):
            raise ValueError("invalid TLS name")
        try:
            normalized = str(ipaddress.ip_address(name))
            if '%' in normalized:
                raise ValueError("invalid scoped address")
            entry = f"IP:{normalized}"
        except ValueError:
            labels = name.rstrip('.').split('.')
            if len(name) > 253 or any(not re.fullmatch(r"[a-zA-Z0-9](?:[a-zA-Z0-9-]{0,61}[a-zA-Z0-9])?", label)
                                      for label in labels):
                raise ValueError("invalid TLS name") from None
            entry = "DNS:" + name.casefold().rstrip('.')
        if entry not in values:
            values.append(entry)
    return ",".join(values)


def renew(site, target):
    spec = site.profile(target).get("tls")
    if not isinstance(spec, dict):
        raise ValueError("configure installation TLS")
    names = san_list(spec.get("names"))
    service = spec.get("reload_service")
    if service is not None and (not isinstance(service, str) or not re.fullmatch(r"[a-zA-Z0-9][a-zA-Z0-9_.-]*", service)):
        raise ValueError("invalid reload service")
    ca = site.site_file(spec.get("ca_certificate"), "CA certificate")
    key = site.site_file(spec.get("ca_key"), "CA private key")
    root = site.site_file(spec.get("output_directory"), "TLS directory", optional=True)
    root.mkdir(parents=True, exist_ok=True)
    cert, private, recorded = (root / name for name in ("server.crt", "server.key", "san.txt"))
    if cert.is_file() and private.is_file() and recorded.is_file() and recorded.read_text().strip() == names:
        check = subprocess.run(["openssl", "x509", "-in", str(cert), "-noout", "-checkend", str(30 * 86400)],
                               stdout=subprocess.DEVNULL, check=False)
        if check.returncode == 0:
            return False
    primary = names.split(',', 1)[0].split(':', 1)[1]
    with tempfile.TemporaryDirectory(prefix=".leaf-", dir=root) as directory:
        work = Path(directory)
        settings = work / "extensions.conf"
        settings.write_text(f"subjectAltName={names}\nbasicConstraints=CA:FALSE\n"
                            "keyUsage=critical,digitalSignature,keyEncipherment\nextendedKeyUsage=serverAuth\n",
                            encoding="ascii")
        next_key, request, leaf = (work / name for name in ("server.key", "server.csr", "leaf.crt"))
        subprocess.run(["openssl", "genpkey", "-algorithm", "RSA", "-pkeyopt", "rsa_keygen_bits:2048",
                        "-out", str(next_key)], check=True, stderr=subprocess.DEVNULL)
        os.chmod(next_key, 0o640)
        subprocess.run(["openssl", "req", "-new", "-key", str(next_key), "-subj", f"/CN={primary}",
                        "-out", str(request)], check=True)
        serial = '0x' + os.urandom(16).hex()
        subprocess.run(["openssl", "x509", "-req", "-in", str(request), "-CA", str(ca), "-CAkey", str(key),
                        "-set_serial", serial, "-sha256", "-days", "397", "-extfile", str(settings), "-out", str(leaf)], check=True)
        chain = work / "server.crt"
        chain.write_bytes(leaf.read_bytes().rstrip() + b"\n" + ca.read_bytes())
        next_names = work / "san.txt"
        next_names.write_text(names + "\n", encoding="ascii")
        next_key.replace(private)
        chain.replace(cert)
        if service:
            command, env = site.compose(target, ["exec", "-T", service, "nginx", "-s", "reload"])
            subprocess.run(command, env=env, check=True)
        next_names.replace(recorded)
    return True
