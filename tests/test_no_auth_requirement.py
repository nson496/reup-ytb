import pytest
from backend.api.auth import get_current_user
from backend.api.channels import list_channels
from backend.api.videos import list_videos
from backend.api.settings import get_settings
from backend.api.system import get_system_status

def test_endpoints_accessible_without_token(test_db):
    """Verify that all management handlers work without needing a JWT authorization token."""
    # 1. get_current_user succeeds with credentials=None
    current_user = get_current_user(credentials=None, db=test_db)
    assert current_user is not None
    assert current_user.username is not None

    # 2. Channels endpoint
    channels = list_channels(current_user=current_user, db=test_db)
    assert isinstance(channels, list)

    # 3. Videos endpoint
    videos = list_videos(current_user=current_user, db=test_db, skip=0, limit=50)
    assert isinstance(videos, list)

    # 4. Settings endpoint
    settings_out = get_settings(current_user=current_user, db=test_db)
    assert settings_out is not None
    assert settings_out.websub_port == 8001

    # 5. System status endpoint
    system_status = get_system_status(current_user=current_user, db=test_db)
    assert system_status.app_version == "1.0.2"
    assert system_status.websub_port == 8001
