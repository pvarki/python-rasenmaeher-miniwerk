"""Test mkcert wrapper"""

import logging
import shutil
from pathlib import Path

import pytest
from cryptography import x509
from cryptography.hazmat.primitives.asymmetric import rsa

from miniwerk.config import MWConfig
from miniwerk.mkcwrap import call_mkcert

LOGGER = logging.getLogger(__name__)


@pytest.mark.parametrize("ktype", ["ecdsa", "rsa"])
@pytest.mark.asyncio
async def test_rsa_config(ktype: str, monkeypatch: pytest.MonkeyPatch) -> None:
    """Test with modified config"""
    with monkeypatch.context() as mpatch:
        mpatch.setenv("MW_KEYTYPE", ktype)
        config = MWConfig()  # type: ignore[call-arg]
        LOGGER.debug(f"config={config}")
        assert config.ci is True
        _, args = await call_mkcert(config)
        if ktype == "rsa":
            assert "--ecdsa" not in args
            assert "--csr" in args
        if ktype == "ecdsa":
            assert "--ecdsa" in args
            assert all(name in args for name in config.fqdns)


@pytest.mark.skipif(not shutil.which("mkcert") or not shutil.which("openssl"), reason="requires mkcert and OpenSSL")
@pytest.mark.parametrize("default_env", ["rsa"], indirect=True)
@pytest.mark.asyncio
async def test_default_rsa_certificates(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Generate an RSA-4096 CA and leaf, then reuse the existing CA."""
    monkeypatch.delenv("MW_KEYTYPE")
    monkeypatch.setenv("CAROOT", str(tmp_path / "mkcert"))
    monkeypatch.setenv("TRUST_STORES", "system")
    config = MWConfig(domain="fixture.example.test", le_email="fixture@example.test", data_path=tmp_path, ci=False)
    root = config.mkcert_path / "rootCA.pem"
    root.parent.mkdir(parents=True)
    root.with_name("rootCA-key.pem").write_bytes(b"orphaned key")
    assert (await call_mkcert(config))[0] == 0
    original = root.read_bytes()
    ca = x509.load_pem_x509_certificate(original)
    assert ca.extensions.get_extension_for_class(x509.SubjectKeyIdentifier).value.digest
    leaf = x509.load_pem_x509_certificate((config.mk_cert_dir / "cert.pem").read_bytes())
    assert leaf.subject == x509.Name(
        [x509.NameAttribute(x509.NameOID.ORGANIZATION_NAME, "mkcert development certificate")]
    )
    san = leaf.extensions.get_extension_for_class(x509.SubjectAlternativeName).value
    assert set(san.get_values_for_type(x509.DNSName)) == set(config.fqdns)
    for certificate in (ca, leaf):
        key = certificate.public_key()
        assert isinstance(key, rsa.RSAPublicKey) and key.key_size == 4096
    leaf.verify_directly_issued_by(ca)
    assert (await call_mkcert(config))[0] == 0
    assert root.read_bytes() == original
