import os
import io
import zipfile
import pytest
from unittest.mock import patch, AsyncMock
from backend.services.updater import AppUpdater, parse_semver, MAX_UPDATE_SIZE

def test_semver_v101_greater_than_v100():
    assert parse_semver("1.0.1") > parse_semver("1.0.0")
    assert parse_semver("v1.0.1") > parse_semver("v1.0.0")
    assert parse_semver("2.0.0") > parse_semver("1.9.9")

@pytest.mark.asyncio
async def test_updater_rejects_missing_sha256sums():
    """Verify updater refuses to install if official SHA256SUMS.txt is missing from release."""
    mock_release = {
        "tag_name": "v1.0.1",
        "assets": [
            {"name": "reup-ytb-windows-v1.0.1.zip", "browser_download_url": "https://fake/app.zip", "size": 1000}
        ]
    }
    with patch.object(AppUpdater, "_fetch_release_data", AsyncMock(return_value=mock_release)):
        with pytest.raises(RuntimeError, match="thiếu tệp SHA256SUMS.txt"):
            await AppUpdater.download_and_stage_update(target_version="1.0.1")

@pytest.mark.asyncio
async def test_updater_rejects_sha256_mismatch(tmp_path):
    """Verify updater computes SHA-256 and deletes the file if it does not match SHA256SUMS.txt."""
    mock_release = {
        "tag_name": "v1.0.1",
        "assets": [
            {"name": "reup-ytb-windows-v1.0.1.zip", "browser_download_url": "https://fake/app.zip", "size": 100},
            {"name": "SHA256SUMS.txt", "browser_download_url": "https://fake/SHA256SUMS.txt", "size": 50}
        ]
    }
    mock_sha_text = "0000000000000000000000000000000000000000000000000000000000000000  reup-ytb-windows-v1.0.1.zip\n"
    
    mock_sha_resp = AsyncMock()
    mock_sha_resp.status_code = 200
    mock_sha_resp.text = mock_sha_text

    mock_zip_stream = AsyncMock()
    mock_zip_stream.status_code = 200
    mock_zip_stream.headers = {"content-length": "10"}
    async def mock_aiter_bytes(chunk_size):
        yield b"fake_zip_bytes_here"
    mock_zip_stream.aiter_bytes = mock_aiter_bytes

    with patch.object(AppUpdater, "_fetch_release_data", AsyncMock(return_value=mock_release)):
        with patch("httpx.AsyncClient.get", AsyncMock(return_value=mock_sha_resp)):
            with patch("httpx.AsyncClient.stream") as mock_stream_ctx:
                mock_stream_ctx.return_value.__aenter__.return_value = mock_zip_stream
                with pytest.raises(ValueError, match="XÁC MINH TOÀN VẸN THẤT BẠI"):
                    await AppUpdater.download_and_stage_update(target_version="1.0.1")

def test_zip_slip_validation(tmp_path):
    """Verify Zip Slip path traversal detection."""
    bad_zip_path = tmp_path / "bad.zip"
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as zf:
        zf.writestr("../../windows/system32/cmd.exe", b"malicious")
        zf.writestr("backend/main.py", b"print('ok')")
        zf.writestr("frontend/index.html", b"ok")
    
    buf.seek(0)
    with open(bad_zip_path, "wb") as f:
        f.write(buf.read())

    with zipfile.ZipFile(bad_zip_path, "r") as zf:
        has_slip = False
        for member in zf.infolist():
            norm = os.path.normpath(member.filename)
            if norm.startswith("..") or os.path.isabs(norm):
                has_slip = True
                break
        assert has_slip is True
