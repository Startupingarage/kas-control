import hashlib
from pathlib import Path
from tempfile import TemporaryDirectory

import pytest

from tools import verify_release


@pytest.mark.parametrize(
    ("checksum_payload", "status", "exit_code"),
    [
        (b"current release", "ok", 0),
        (b"previous release", "mismatch", 1),
        (None, "no-checksum", 0),
    ],
)
def test_local_release_status(checksum_payload, status, exit_code, monkeypatch, capsys):
    def reject_network(*args, **kwargs):
        pytest.fail("Local verification attempted a network request")

    monkeypatch.setattr(verify_release, "urlopen", reject_network)

    with TemporaryDirectory(prefix="kas release ") as scratch:
        directory = Path(scratch)
        name = "Kas Control.zip"
        (directory / name).write_bytes(b"current release")
        if checksum_payload is not None:
            digest = hashlib.sha256(checksum_payload).hexdigest().upper()
            (directory / f"{name}.sha256").write_text(
                f"{digest} *{name}\n", encoding="utf-8-sig"
            )

        assert verify_release.main(["--local", str(directory)]) == exit_code
        assert capsys.readouterr().out.splitlines() == [f"{status} {name}"]


def test_shared_sums_file_and_strict(monkeypatch, capsys):
    monkeypatch.setattr(verify_release, "urlopen", lambda *a, **k: pytest.fail("network"))
    with TemporaryDirectory() as scratch:
        directory = Path(scratch)
        (directory / "Kas-Control-4.0.zip").write_bytes(b"pult")
        (directory / "router.zip").write_bytes(b"tampered")
        (directory / "notes.txt").write_bytes(b"x")
        (directory / "SHA256SUMS.txt").write_text(
            f"{hashlib.sha256(b'pult').hexdigest()}  Kas-Control-4.0.zip\n"
            f"{hashlib.sha256(b'router').hexdigest()} *router.zip\n", encoding="utf-8")
        assert verify_release.main(["--local", str(directory)]) == 1
        assert capsys.readouterr().out.splitlines() == [
            "ok Kas-Control-4.0.zip", "no-checksum notes.txt", "mismatch router.zip"]
        (directory / "router.zip").write_bytes(b"router")
        assert verify_release.main(["--local", str(directory)]) == 0
        capsys.readouterr()
        assert verify_release.main(["--local", str(directory), "--strict"]) == 1
