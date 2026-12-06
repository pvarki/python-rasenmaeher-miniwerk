"""Wrap mkcert calls"""

import fcntl
import logging
import shlex
import tempfile
from pathlib import Path

from .config import KeyType, MWConfig
from .helpers import call_cmd, certs_copy, mkcert_ca_cert
from .jwt import PRIVDIR_MODE

LOGGER = logging.getLogger(__name__)


async def ensure_rsa_ca(certificate: Path) -> None:
    """Create mkcert's local CA with an RSA-4096 key on first use."""
    key = certificate.with_name("rootCA-key.pem")
    if certificate.exists():
        return
    certificate.parent.mkdir(mode=PRIVDIR_MODE, parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=certificate.parent) as scratch:
        staged_certificate = Path(scratch) / certificate.name
        staged_key = Path(scratch) / key.name
        args = [
            "openssl",
            "req",
            "-x509",
            "-newkey",
            "rsa:4096",
            "-nodes",
            "-sha256",
            "-days",
            "3650",
            "-subj",
            "/CN=mkcert development CA",
            "-addext",
            "basicConstraints=critical,CA:TRUE,pathlen:0",
            "-addext",
            "keyUsage=critical,keyCertSign,cRLSign",
            "-addext",
            "subjectKeyIdentifier=hash",
            "-keyout",
            str(staged_key),
            "-out",
            str(staged_certificate),
        ]
        if await call_cmd(shlex.join(args)):
            raise RuntimeError("Failed to generate the mkcert CA")
        # Serialize recovery and publication across Miniwerk processes.
        with certificate.with_suffix(".lock").open("a") as lock:
            fcntl.flock(lock, fcntl.LOCK_EX)
            if certificate.exists():
                return
            key.unlink(missing_ok=True)
            key.hardlink_to(staged_key)
            certificate.hardlink_to(staged_certificate)


async def call_mkcert_rsa(config: MWConfig, scratch: Path) -> tuple[int, list[str]]:
    """Generate an RSA-4096 leaf key and let mkcert sign its CSR."""
    csr = scratch / "request.pem"
    key = scratch / "privkey.pem"
    certificate = scratch / "cert.pem"
    args = ["--cert-file", str(certificate), "--csr", str(csr)]
    if config.ci:
        return 0, args
    await ensure_rsa_ca(mkcert_ca_cert())
    names = ",".join(f"DNS:{name}" for name in config.fqdns)
    openssl_args = [
        "openssl",
        "req",
        "-new",
        "-newkey",
        "rsa:4096",
        "-nodes",
        "-sha256",
        "-keyout",
        str(key),
        "-out",
        str(csr),
        "-subj",
        "/O=mkcert development certificate",
        "-addext",
        f"subjectAltName={names}",
    ]
    if await call_cmd(shlex.join(openssl_args)):
        raise RuntimeError("Failed to generate the mkcert CSR")
    retcode = await call_cmd(shlex.join(["mkcert", *args]))
    if retcode == 0:
        key.replace(config.mk_cert_dir / key.name)
        certificate.replace(config.mk_cert_dir / certificate.name)
    return retcode, args


async def call_mkcert(config: MWConfig) -> tuple[int, list[str]]:
    """Run mkcert and write the chain. Returned RSA args refer to a removed staging directory."""
    config.mk_cert_dir.mkdir(parents=True, exist_ok=True)
    config.mk_cert_dir.chmod(PRIVDIR_MODE)
    if config.keytype == KeyType.RSA:
        with tempfile.TemporaryDirectory(dir=config.mk_cert_dir) as scratch:
            retcode, args = await call_mkcert_rsa(config, Path(scratch))
    else:
        args = [
            "--cert-file",
            str(config.mk_cert_dir / "cert.pem"),
            "--key-file",
            str(config.mk_cert_dir / "privkey.pem"),
            "--ecdsa",
            *config.fqdns,
        ]
        retcode = 0 if config.ci else await call_cmd(shlex.join(["mkcert", *args]))
    if retcode == 0 and not config.ci:
        fullchain = (config.mk_cert_dir / "cert.pem").read_bytes()
        fullchain += mkcert_ca_cert().read_bytes()
        (config.mk_cert_dir / "fullchain.pem").write_bytes(fullchain)
    return retcode, args


async def get_mk_certs() -> Path:
    """Get certs from mkcert, copy them to the configured path, return configured path"""
    config = MWConfig.singleton()
    retcode, _ = await call_mkcert(config)
    if retcode != 0:
        raise RuntimeError("mkcert returned error")
    copydir = config.le_copy_path / config.le_cert_name
    certs_copy(copydir, config.mk_cert_dir)
    pubdir = Path("/ca_public")
    pubdir.mkdir(parents=True, exist_ok=True)
    capath = pubdir / "miniwerk_ca.pem"
    capath.write_bytes(mkcert_ca_cert().read_bytes())
    LOGGER.info(f"Wrote {capath}")
    return copydir
