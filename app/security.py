"""Spring 백엔드 -> AI 서버 내부 호출 보호 의존성.

프론트엔드는 Spring에만 요청하고 Spring이 사용자 권한을 검증한 뒤 이 서버를 호출합니다.
배포 환경에서 외부 직접 호출을 막기 위해 `INTERNAL_API_TOKEN`이 설정된 경우에만
`X-Internal-Token` 헤더를 상수 시간 비교(`hmac.compare_digest`)로 검증합니다.

[바꿀 수 있는 부분]
- 서버 간 인증 방식을 mTLS나 내부 JWT로 바꾸고 싶다면 이 파일의 의존성만 교체하면 됩니다.
"""

from __future__ import annotations

import hmac
from typing import Annotated

from fastapi import Depends, Header

from app.config import Settings, get_settings
from app.errors import unauthorized


def require_internal_token(
    settings: Annotated[Settings, Depends(get_settings)],
    x_internal_token: Annotated[str | None, Header()] = None,
) -> None:
    """INTERNAL_API_TOKEN이 설정된 환경에서는 일치하는 X-Internal-Token 헤더를 요구합니다."""
    expected = settings.internal_api_token
    if not expected:
        return
    if not x_internal_token or not hmac.compare_digest(x_internal_token, expected):
        raise unauthorized()
