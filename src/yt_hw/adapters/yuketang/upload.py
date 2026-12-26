"""Encrypted exercise-attachment upload token and minimal OSS PutObject uploader."""

from __future__ import annotations

import base64
import hashlib
import hmac
import json
import re
from dataclasses import dataclass, field
from datetime import UTC, datetime
from email.utils import format_datetime
from pathlib import Path
from urllib.parse import quote
from uuid import uuid4

import httpx
from cryptography.hazmat.primitives.ciphers import Cipher, algorithms, modes

from yt_hw.domain.errors import GatewayError

_SEED = "xuetangX2014"
_PAD_ALPHABET = "RainClassroom"
_SUFFIX_RE = re.compile(r"^\.[a-z0-9]{1,10}$")


@dataclass(frozen=True, slots=True)
class UploadCredentials:
    """Short-lived STS credentials; secrets are excluded from repr."""

    access_key_id: str = field(repr=False)
    access_key_secret: str = field(repr=False)
    security_token: str = field(repr=False)
    bucket_name: str
    upload_dir: str
    cdn_host: str
    region: str = "oss-cn-beijing"
    expiration: datetime | None = None


def _key_material() -> bytes:
    seed = _SEED
    if len(seed) >= 43:
        key_text = seed[:43]
    else:
        padding = 43 - len(seed)
        key_text = seed + _PAD_ALPHABET[padding % len(_PAD_ALPHABET)] * padding
    raw = base64.b64decode(key_text + "=")
    if len(raw) < 32:
        raise GatewayError("附件上传凭据密钥长度不足")
    return raw


def decrypt_upload_token(encrypted: str) -> UploadCredentials:
    """Decrypt ``data.upload`` using the web client's AES-CBC convention."""

    try:
        ciphertext = base64.b64decode(encrypted, validate=True)
        if not ciphertext or len(ciphertext) % 16:
            raise ValueError("ciphertext length is not a valid AES block multiple")
        material = _key_material()
        decryptor = Cipher(
            algorithms.AES(material[:32]),
            modes.CBC(material[:16]),
        ).decryptor()
        padded = decryptor.update(ciphertext) + decryptor.finalize()
        pad = padded[-1]
        if 1 <= pad <= 32:
            padded = padded[:-pad]
        inner = base64.b64decode(padded)
        parsed = json.loads(inner.decode("utf-8"))
    except GatewayError:
        raise
    except Exception as exc:
        raise GatewayError(f"无法解密附件上传凭据: {type(exc).__name__}") from exc
    if not isinstance(parsed, dict):
        raise GatewayError("附件上传凭据不是 JSON 对象")
    raw_credentials = parsed.get("credentials")
    cdn_host = parsed.get("cdn_host")
    raw_region = parsed.get("region")
    if not isinstance(raw_credentials, dict) or not isinstance(cdn_host, str):
        raise GatewayError("附件上传凭据缺少 credentials/cdn_host")
    required = (
        "AccessKeyId",
        "AccessKeySecret",
        "SecurityToken",
        "BucketName",
        "UploadDir",
    )
    values: dict[str, str] = {}
    for key in required:
        value = raw_credentials.get(key)
        if not isinstance(value, str) or not value:
            raise GatewayError(f"附件上传凭据缺少 {key}")
        values[key] = value
    expiration_raw = raw_credentials.get("Expiration")
    expiration: datetime | None = None
    if isinstance(expiration_raw, str) and expiration_raw:
        try:
            expiration = datetime.fromisoformat(expiration_raw.replace("Z", "+00:00"))
        except ValueError:
            expiration = None
        if expiration is not None and expiration.tzinfo is None:
            expiration = expiration.replace(tzinfo=UTC)
    return UploadCredentials(
        access_key_id=values["AccessKeyId"],
        access_key_secret=values["AccessKeySecret"],
        security_token=values["SecurityToken"],
        bucket_name=values["BucketName"],
        upload_dir=values["UploadDir"],
        cdn_host=cdn_host,
        region=raw_region if isinstance(raw_region, str) and raw_region else "oss-cn-beijing",
        expiration=expiration,
    )


def make_object_name(upload_dir: str, file_name: str) -> str:
    """Create a safe, unique OSS object key preserving only a safe suffix."""

    suffix = Path(file_name).suffix.lower()
    if _SUFFIX_RE.fullmatch(suffix) is None:
        suffix = ""
    token = uuid4().hex[:20]
    prefix = upload_dir.strip("/")
    return f"{prefix}/{token}{suffix}" if prefix else f"{token}{suffix}"


class OssUploader:
    """Minimal OSS V1 PutObject client for the STS-authorized attachment bucket."""

    def __init__(
        self,
        *,
        timeout_s: float = 120.0,
        retries: int = 2,
        transport: httpx.BaseTransport | None = None,
    ) -> None:
        self._timeout_s = timeout_s
        self._retries = max(0, retries)
        self._transport = transport

    def upload(
        self,
        credentials: UploadCredentials,
        object_name: str,
        data: bytes,
        content_type: str,
    ) -> str:
        """PUT one object without cookies and return its CDN URL."""

        endpoint = f"{credentials.bucket_name}.{credentials.region}.aliyuncs.com"
        url = f"https://{endpoint}/{quote(object_name, safe='/~-._')}"
        last_error: Exception | None = None
        for attempt in range(self._retries + 1):
            date = format_datetime(datetime.now(UTC), usegmt=True)
            string_to_sign = (
                f"PUT\n\n{content_type}\n{date}\n"
                f"x-oss-security-token:{credentials.security_token}\n"
                f"/{credentials.bucket_name}/{object_name}"
            )
            signature = base64.b64encode(
                hmac.new(
                    credentials.access_key_secret.encode("utf-8"),
                    string_to_sign.encode("utf-8"),
                    hashlib.sha1,
                ).digest()
            ).decode("ascii")
            headers = {
                "Date": date,
                "Content-Type": content_type,
                "x-oss-security-token": credentials.security_token,
                "Authorization": f"OSS {credentials.access_key_id}:{signature}",
            }
            try:
                with httpx.Client(
                    timeout=self._timeout_s,
                    transport=self._transport,
                    follow_redirects=False,
                ) as client:
                    response = client.put(url, content=data, headers=headers)
            except httpx.HTTPError as exc:
                last_error = exc
                if attempt < self._retries:
                    continue
                raise GatewayError(f"附件上传网络失败: {type(exc).__name__}") from exc
            if response.status_code in {200, 201}:
                return f"{credentials.cdn_host.rstrip('/')}/{quote(object_name, safe='/~-._')}"
            if response.status_code >= 500 and attempt < self._retries:
                last_error = GatewayError(f"附件上传服务端错误 HTTP {response.status_code}")
                continue
            raise GatewayError(f"附件上传失败: HTTP {response.status_code}")
        raise GatewayError(
            f"附件上传失败: {type(last_error).__name__ if last_error else 'unknown'}"
        )
