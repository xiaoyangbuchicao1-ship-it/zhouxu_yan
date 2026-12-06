"""Pluggable MinerU PDF parser supporting both remote API/worker and local isolated SDK."""

from __future__ import annotations

import json
import os
import subprocess
from pathlib import Path
from uuid import uuid4

import httpx

from backend.adapters.llm.endpoint_policy import (
    EndpointPolicyError,
    local_model_hosts_enabled,
    pinned_transport,
    validate_model_endpoint,
)
from backend.adapters.parsing.adapters.common import (
    infer_media_type,
    local_path,
    material_id,
    material_name,
    unit_id,
)
from backend.contracts.modules.materials import (
    MaterialInput,
    MaterialLocator,
    MaterialManifest,
    MaterialUnit,
    ParsedMaterial,
)


class MinerUAdapter:
    name = "mineru-4.1.4"

    def __init__(self, settings):
        self.settings = settings

    def can_handle(self, material: MaterialInput) -> bool:
        if not self.settings.mineru_enabled:
            return False
        return (
            infer_media_type(material) == "application/pdf"
            or local_path(material).suffix.lower() == ".pdf"
        )

    def parse(self, material: MaterialInput) -> ParsedMaterial:
        if self.settings.mineru_mode == "remote":
            return self._parse_remote(material)
        return self._parse_local(material)

    def _unavailable_manifest(self, material: MaterialInput, code: str, reason: str) -> ParsedMaterial:
        return ParsedMaterial(
            manifest=MaterialManifest(
                material_id=material_id(material),
                name=material_name(material),
                uri=material.uri,
                media_type=infer_media_type(material),
                parser=self.name,
                status="unavailable",
                errors=[code],
                missing_ranges=[reason],
            )
        )

    def _parse_remote(self, material: MaterialInput) -> ParsedMaterial:
        endpoint = (self.settings.mineru_endpoint or os.environ.get("ZHOUXU_MINERU_ENDPOINT", "")).strip()
        if not endpoint:
            return self._unavailable_manifest(material, "mineru_endpoint_unconfigured", "未配置 MinerU 服务端点")
        path = local_path(material)
        if path.stat().st_size > self.settings.max_file_bytes:
            return self._unavailable_manifest(material, "file_too_large", "文件超过解析上限")

        key = material_id(material)
        api_key = (self.settings.mineru_api_key or os.environ.get("ZHOUXU_MINERU_API_KEY", "")).strip()
        headers = {"Authorization": f"Bearer {api_key}"} if api_key else {}
        try:
            allow_local = local_model_hosts_enabled()
            validate_model_endpoint(endpoint, allow_local=allow_local)
            with httpx.Client(
                timeout=self.settings.mineru_timeout_seconds,
                follow_redirects=False,
                trust_env=False,
                transport=pinned_transport(allow_local=allow_local),
            ) as client:
                with path.open("rb") as stream:
                    response = client.post(
                        endpoint,
                        headers=headers,
                        files={"files": (path.name, stream, "application/pdf")},
                        data={"return_md": "true", "backend": "pipeline"},
                    )
            if not response.is_success:
                return self._unavailable_manifest(material, f"mineru_remote_http_{response.status_code}", "MinerU 远程服务响应失败")
            payload = response.json()
        except (EndpointPolicyError, httpx.HTTPError, ValueError) as exc:
            return self._unavailable_manifest(material, f"mineru_remote_failed:{type(exc).__name__}", "MinerU 远程解析不可用")

        md_text = self._extract_remote_markdown(payload, path.stem)
        if not md_text:
            return self._unavailable_manifest(material, "mineru_remote_empty", "MinerU 远程未返回正文")

        unit = MaterialUnit(
            unit_id=unit_id(key, "page", "mineru"),
            material_id=key,
            kind="text",
            locator=MaterialLocator(kind="page", value="1", label="MinerU 结构化全文"),
            text=md_text,
            metadata={"source": "mineru_remote"},
        )
        return ParsedMaterial(
            manifest=MaterialManifest(
                material_id=key,
                name=material_name(material),
                uri=material.uri,
                media_type="application/pdf",
                status="available",
                parser=self.name,
                summary=md_text[: self.settings.preview_chars],
                unit_count=1,
                available_units=[unit.unit_id],
            ),
            units=[unit],
        )

    @staticmethod
    def _extract_remote_markdown(payload: object, stem: str) -> str:
        if not isinstance(payload, dict):
            return ""
        for field in ("md_content", "markdown", "text"):
            if isinstance(payload.get(field), str) and payload[field].strip():
                return payload[field].strip()
        results = payload.get("results")
        if isinstance(results, dict):
            entry = results.get(stem) or next(iter(results.values()), None)
            if isinstance(entry, dict):
                for field in ("md_content", "markdown", "text"):
                    if isinstance(entry.get(field), str) and entry[field].strip():
                        return entry[field].strip()
        return ""

    def _parse_local(self, material: MaterialInput) -> ParsedMaterial:
        executable = Path(self.settings.mineru_python)
        if not executable.is_absolute():
            executable = Path(__file__).resolve().parents[4] / executable
        if not executable.is_file():
            return self._unavailable_manifest(material, "mineru_isolated_environment_unavailable", "MinerU 独立运行环境尚未安装")
        if not self.settings.mineru_runtime_ready:
            return self._unavailable_manifest(material, "mineru_local_runtime_not_prepared_no_inference_started", "本地权重与运行环境尚未确认就绪")
        if not self.settings.mineru_runtime_revision:
            return self._unavailable_manifest(material, "mineru_weights_and_config_revision_unconfirmed", "本地权重与影响结果的配置指纹尚未记录")

        root = Path(material.metadata["_artifact_root"])
        root.mkdir(parents=True, exist_ok=True)
        output = root / ("worker-" + uuid4().hex + ".json")
        packet = {
            "material": material.model_dump(mode="json"),
            "output": str(output),
            "settings": {
                "mineru_version": self.settings.mineru_version,
                "mineru_tier": self.settings.mineru_tier,
                "mineru_runtime_ready": True,
            },
        }
        env = dict(os.environ)
        env.update({"HF_HUB_OFFLINE": "1", "TRANSFORMERS_OFFLINE": "1", "MODELSCOPE_OFFLINE": "1", "MINERU_TELEMETRY_DISABLED": "1"})
        try:
            completed = subprocess.run(
                [str(executable), str(Path(__file__).with_name("mineru_worker.py"))],
                input=json.dumps(packet),
                text=True,
                encoding="utf-8",
                env=env,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                timeout=self.settings.mineru_timeout_seconds,
                check=False,
            )
            if completed.returncode or not output.is_file():
                raise ValueError("mineru_worker_failed")
            data = json.loads(output.read_text(encoding="utf-8"))
            data["manifest"]["uri"] = material.uri
            return ParsedMaterial.model_validate(data)
        except (OSError, ValueError, subprocess.TimeoutExpired):
            return self._unavailable_manifest(material, "mineru_local_worker_failed_or_timed_out", "MinerU 本地执行失败或超时")
        finally:
            output.unlink(missing_ok=True)
