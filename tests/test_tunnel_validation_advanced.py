import httpx
import pytest
from unittest.mock import patch, AsyncMock, MagicMock
from backend.api.settings import test_tunnel_connection as run_test_tunnel_connection
from backend.models.schemas import TunnelTestRequest
from backend.models.database_models import User

@pytest.mark.asyncio
async def test_tunnel_safe_only_with_websub_receiver_json():
    dummy_user = User(username="admin")
    
    # 1. Non-JSON HTTP 200 response (e.g. HTML or plain text) must be marked UNSAFE
    mock_resp_html = MagicMock(spec=httpx.Response)
    mock_resp_html.status_code = 200
    mock_resp_html.json.side_effect = ValueError("Not JSON")
    
    with patch.object(httpx.AsyncClient, "get", new_callable=AsyncMock) as mock_get:
        mock_get.return_value = mock_resp_html
        res = await run_test_tunnel_connection(TunnelTestRequest(url="https://valid-tunnel.trycloudflare.com"), dummy_user)
        assert res.success is False
        assert res.is_safe_port is False
        assert "không phải JSON" in res.message

    # 2. HTTP 200 with service == "management_api" must trigger severe security alert
    mock_resp_mgmt = MagicMock(spec=httpx.Response)
    mock_resp_mgmt.status_code = 200
    mock_resp_mgmt.json.return_value = {"service": "management_api", "port": 8000}

    with patch.object(httpx.AsyncClient, "get", new_callable=AsyncMock) as mock_get:
        mock_get.return_value = mock_resp_mgmt
        res = await run_test_tunnel_connection(TunnelTestRequest(url="https://valid-tunnel.trycloudflare.com"), dummy_user)
        assert res.success is False
        assert res.is_safe_port is False
        assert "CẢNH BÁO BẢO MẬT NGHIÊM TRỌNG" in res.message
        assert "8000" in res.message

    # 3. HTTP 403 response indicates management port blocked tunnel host
    mock_resp_403 = MagicMock(spec=httpx.Response)
    mock_resp_403.status_code = 403

    with patch.object(httpx.AsyncClient, "get", new_callable=AsyncMock) as mock_get:
        mock_get.return_value = mock_resp_403
        res = await run_test_tunnel_connection(TunnelTestRequest(url="https://valid-tunnel.trycloudflare.com"), dummy_user)
        assert res.success is False
        assert res.is_safe_port is False
        assert "403" in res.message

    # 4. HTTP 200 with service == "websub_receiver" is the ONLY condition declared safe
    mock_resp_ok = MagicMock(spec=httpx.Response)
    mock_resp_ok.status_code = 200
    mock_resp_ok.json.return_value = {"service": "websub_receiver", "port": 8001}

    with patch.object(httpx.AsyncClient, "get", new_callable=AsyncMock) as mock_get:
        mock_get.return_value = mock_resp_ok
        res = await run_test_tunnel_connection(TunnelTestRequest(url="https://valid-tunnel.trycloudflare.com"), dummy_user)
        assert res.success is True
        assert res.is_safe_port is True
        assert "Kết nối thành công" in res.message
