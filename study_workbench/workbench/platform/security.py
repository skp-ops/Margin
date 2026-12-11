"""Local request boundaries and macOS Keychain-backed model secrets."""

from __future__ import annotations

import os
import re
import secrets
import subprocess
import sys
from pathlib import Path
from typing import Any, Callable


WORKBENCH_CLIENT_HEADER = "X-Workbench-Client"
WORKBENCH_CLIENT_VALUE = "periodical-workbench-web"
WORKBENCH_SESSION_COOKIE = "periodical_workbench_session"
KEYCHAIN_SERVICE = "com.periodical.workbench.model-key"
WRITE_METHODS = {"POST", "PATCH", "DELETE"}


class SecurityError(RuntimeError):
    def __init__(self, message: str, status: int = 403):
        super().__init__(message)
        self.status = status


def _default_local_hosts() -> set[str]:
    configured = {
        item.strip().lower()
        for item in os.environ.get("WORKBENCH_ALLOWED_HOSTS", "").split(",")
        if item.strip()
    }
    return {"127.0.0.1", "localhost", "::1", *configured}


class LocalRequestGuard:
    """Validate Host, Origin, cookie session, and anti-CSRF client headers."""

    def __init__(
        self,
        *,
        session_token: str | None = None,
        allowed_hosts: set[str] | None = None,
    ):
        self.session_token = session_token or secrets.token_urlsafe(32)
        self.allowed_hosts = {
            host.lower().strip("[]")
            for host in (allowed_hosts or _default_local_hosts())
        }

    def allowed_host_headers(self, port: int) -> set[str]:
        headers = {
            f"127.0.0.1:{port}",
            f"localhost:{port}",
            f"[::1]:{port}",
        }
        for host in self.allowed_hosts:
            if ":" in host and not host.startswith("["):
                headers.add(f"[{host}]:{port}")
            else:
                headers.add(f"{host}:{port}")
        return headers

    def allowed_origins(self, port: int) -> set[str]:
        return {
            f"http://{host}"
            for host in self.allowed_host_headers(port)
        }

    def validate_request(self, method: str, headers: Any, port: int) -> None:
        host = str(headers.get("Host") or "").strip().lower()
        if host not in self.allowed_host_headers(port):
            raise SecurityError("拒绝非本机 Host 请求。", 403)
        origin = str(headers.get("Origin") or "").strip()
        if origin and origin.rstrip("/") not in self.allowed_origins(port):
            raise SecurityError("拒绝来自非工作台 Origin 的请求。", 403)
        if method.upper() not in WRITE_METHODS:
            return
        client = str(headers.get(WORKBENCH_CLIENT_HEADER) or "").strip()
        if client != WORKBENCH_CLIENT_VALUE:
            raise SecurityError("写操作缺少本地工作台请求标识。", 403)
        cookie = self._cookie_value(headers.get("Cookie", ""))
        if not cookie or not secrets.compare_digest(cookie, self.session_token):
            raise SecurityError(
                "本地工作台会话已失效，请刷新页面后重试。",
                401,
            )

    @staticmethod
    def _cookie_value(raw_cookie: str) -> str:
        for part in str(raw_cookie or "").split(";"):
            name, separator, value = part.strip().partition("=")
            if separator and name == WORKBENCH_SESSION_COOKIE:
                return value
        return ""

    def cookie_header(self) -> str:
        return (
            f"{WORKBENCH_SESSION_COOKIE}={self.session_token}; "
            "Path=/; HttpOnly; SameSite=Strict"
        )


class SecretStoreError(RuntimeError):
    def __init__(self, message: str, status: int = 409):
        super().__init__(message)
        self.status = status


class KeychainSecretStore:
    """Keep model secrets in macOS Keychain and expose metadata only."""

    def __init__(
        self,
        *,
        service: str = KEYCHAIN_SERVICE,
        runner: Callable[..., subprocess.CompletedProcess] = subprocess.run,
        security_binary: str = "/usr/bin/security",
    ):
        self.service = service
        self.runner = runner
        self.security_binary = security_binary

    @property
    def available(self) -> bool:
        return sys.platform == "darwin" and Path(self.security_binary).is_file()

    @staticmethod
    def normalize_account(account: Any) -> str:
        value = str(account or "").strip()
        if not re.fullmatch(r"[A-Za-z0-9_.:-]{1,160}", value):
            raise SecretStoreError("Keychain 模型标识无效。", 400)
        return value

    def _run(
        self,
        args: list[str],
        *,
        input_text: str | None = None,
    ) -> subprocess.CompletedProcess:
        if not self.available:
            raise SecretStoreError("当前系统不支持 macOS 钥匙串。", 400)
        try:
            return self.runner(
                [self.security_binary, *args],
                check=False,
                capture_output=True,
                text=True,
                input=input_text,
                timeout=20,
            )
        except (OSError, subprocess.SubprocessError) as exc:
            raise SecretStoreError(
                "无法访问 macOS 钥匙串，请检查系统权限。",
                503,
            ) from exc

    def store(self, account: str, secret: str) -> dict:
        normalized = self.normalize_account(account)
        value = str(secret or "").strip()
        if not value:
            raise SecretStoreError("API Key 不能为空。", 400)
        if len(value) > 16_384:
            raise SecretStoreError("API Key 长度异常。", 400)
        result = self._run(
            [
                "add-generic-password",
                "-U",
                "-a",
                normalized,
                "-s",
                self.service,
                "-w",
            ],
            input_text=f"{value}\n",
        )
        if result.returncode != 0:
            raise SecretStoreError("保存到 macOS 钥匙串失败。", 503)
        return {
            "stored": True,
            "account": normalized,
            "service": self.service,
        }

    def get(self, account: str) -> str:
        normalized = self.normalize_account(account)
        result = self._run(
            [
                "find-generic-password",
                "-a",
                normalized,
                "-s",
                self.service,
                "-w",
            ]
        )
        if result.returncode != 0:
            return ""
        return str(result.stdout or "").rstrip("\r\n")

    def delete(self, account: str) -> dict:
        normalized = self.normalize_account(account)
        result = self._run(
            [
                "delete-generic-password",
                "-a",
                normalized,
                "-s",
                self.service,
            ]
        )
        return {
            "deleted": result.returncode == 0,
            "account": normalized,
            "service": self.service,
        }

    def status(self, account: str) -> dict:
        normalized = self.normalize_account(account)
        return {
            "available": self.available,
            "stored": bool(self.get(normalized)) if self.available else False,
            "account": normalized,
            "service": self.service,
        }


def hydrate_model_secrets(value: Any, store: KeychainSecretStore) -> Any:
    """Resolve Keychain references before model-chain normalization."""
    if isinstance(value, list):
        return [hydrate_model_secrets(item, store) for item in value]
    if not isinstance(value, dict):
        return value
    hydrated = {
        key: hydrate_model_secrets(item, store)
        for key, item in value.items()
    }
    account = str(
        hydrated.get("keychain_account")
        or hydrated.get("keychainAccount")
        or ""
    ).strip()
    if account and not str(hydrated.get("api_key") or "").strip():
        secret = store.get(account)
        if not secret:
            raise SecretStoreError(
                f"模型“{hydrated.get('name') or hydrated.get('model_id') or account}”的钥匙串密钥不存在，请重新保存模型。",
                409,
            )
        hydrated["api_key"] = secret
        hydrated["keychain_account"] = account
    return hydrated
