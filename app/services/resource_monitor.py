"""Métricas de recursos e recomendações de perfil de execução."""

import importlib
import json
import logging
import os
import re
import subprocess
import threading
import time
from functools import lru_cache

import psutil

logger = logging.getLogger(__name__)


class ResourceMonitor:
    """Monitora o processo Flask atual e recomenda configurações de execução."""

    _gpu_lock = threading.Lock()
    _gpu_metrics: tuple[float, str] = (0.0, "")
    _gpu_last_refresh = 0.0
    _gpu_refreshing = False

    def __init__(self) -> None:
        self._process = psutil.Process(os.getpid())

    def get_metrics(self) -> dict[str, int | float | str]:
        """Retorna métricas do processo atual e do sistema."""
        memory = psutil.virtual_memory()
        gpu_percent, gpu_name = self._get_gpu_metrics()
        return {
            "app_cpu_percent": round(self._process.cpu_percent(interval=None), 2),
            "app_ram_mb": round(self._process.memory_info().rss / (1024 * 1024), 2),
            "system_ram_percent": round(memory.percent, 2),
            "cpu_cores": psutil.cpu_count(logical=True) or 1,
            "total_ram_gb": round(memory.total / (1024**3), 2),
            "gpu_percent": gpu_percent,
            "gpu_name": gpu_name,
        }

    @classmethod
    def _get_gpu_metrics(cls) -> tuple[float, str]:
        with cls._gpu_lock:
            if not cls._gpu_refreshing and (
                not cls._gpu_last_refresh or time.monotonic() - cls._gpu_last_refresh >= 4
            ):
                cls._gpu_refreshing = True
                threading.Thread(target=cls._refresh_gpu_metrics, daemon=True).start()
            return cls._gpu_metrics

    @classmethod
    def _refresh_gpu_metrics(cls) -> None:
        try:
            percent, name = cls._query_windows_gpu() if os.name == "nt" else (None, "")
            if percent is None:
                fallback_percent, fallback_name = cls._query_nvidia_gpu()
                percent = fallback_percent
                name = fallback_name or name
            with cls._gpu_lock:
                cls._gpu_metrics = (round(percent if percent is not None else 0.0, 1), name)
        finally:
            with cls._gpu_lock:
                cls._gpu_last_refresh = time.monotonic()
                cls._gpu_refreshing = False

    @staticmethod
    def _query_windows_gpu() -> tuple[float | None, str]:
        script = r"""
$ErrorActionPreference = 'Stop'
[Console]::OutputEncoding = [System.Text.Encoding]::UTF8
$names = @()
$samples = $null
try { $names = @(Get-CimInstance Win32_VideoController | ForEach-Object { $_.Name }) } catch {}
try {
    $samples = @(Get-CimInstance Win32_PerfFormattedData_GPUPerformanceCounters_GPUEngine |
        Where-Object { $_.Name -like '*engtype_3D' } |
        ForEach-Object { @{ instance = $_.Name; value = $_.UtilizationPercentage } })
} catch {}
@{ name = ($names -join ', '); samples = $samples } | ConvertTo-Json -Compress -Depth 4
"""
        try:
            result = subprocess.run(
                ["powershell.exe", "-NoProfile", "-NonInteractive", "-Command", script],
                capture_output=True, text=True, encoding="utf-8", check=True, timeout=1.5,
                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
            )
            data = json.loads(result.stdout)
            name = data.get("name") or ""
            samples = data.get("samples")
            if not isinstance(samples, list) or not samples:
                logger.debug("Contador 3D da GPU indisponível.")
                return None, name
            engines: dict[str, float] = {}
            for sample in samples:
                engine = re.sub(r"^pid_\d+_", "", sample["instance"], flags=re.IGNORECASE)
                engines[engine] = engines.get(engine, 0.0) + max(0.0, float(sample["value"]))
            return round(min(100.0, max(engines.values(), default=0.0)), 1), name
        except (OSError, subprocess.SubprocessError, ValueError, TypeError, KeyError) as exc:
            logger.debug("Telemetria de GPU do Windows indisponível: %s", exc)
            return None, ""

    @staticmethod
    def _query_nvidia_gpu() -> tuple[float | None, str]:
        try:
            result = subprocess.run(
                ["nvidia-smi", "--query-gpu=utilization.gpu,name",
                 "--format=csv,noheader,nounits"],
                capture_output=True, text=True, check=True, timeout=1.5,
                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
            )
            rows = [line.split(",", 1) for line in result.stdout.splitlines() if line.strip()]
            if not rows:
                raise ValueError("nvidia-smi não retornou dispositivos")
            percent = max(float(row[0].strip()) for row in rows)
            return round(min(100.0, max(0.0, percent)), 1), ", ".join(row[1].strip() for row in rows)
        except (OSError, subprocess.SubprocessError, ValueError, IndexError) as exc:
            logger.debug("Telemetria NVIDIA indisponível: %s", exc)
            return None, ""

    def detect_best_profile(self) -> str:
        """Escolhe um perfil com base na memória, CPU e GPU disponível."""
        metrics = self.get_metrics()
        total_ram_gb = float(metrics["total_ram_gb"])
        cpu_cores = int(metrics["cpu_cores"])

        if total_ram_gb < 8 or cpu_cores < 4:
            return "lite"
        if total_ram_gb >= 16 and cpu_cores >= 8 and self._has_gpu():
            return "ultra_gpu"
        return "balanced"

    def get_profile_config(self, profile_name: str) -> dict[str, str | int]:
        """Retorna recomendações de inferência e amostragem para um perfil."""
        resolved_profile = (
            self.detect_best_profile() if profile_name == "auto" else profile_name
        )
        profiles: dict[str, dict[str, str | int]] = {
            "lite": {
                "whisper_model": "tiny",
                "compute_type": "int8",
                "opencv_fps_sample": 1,
                "max_workers": 1,
            },
            "balanced": {
                "whisper_model": "base",
                "compute_type": "int8",
                "opencv_fps_sample": 2,
                "max_workers": 2,
            },
            "ultra_gpu": {
                "whisper_model": "medium",
                "compute_type": "float16",
                "opencv_fps_sample": 5,
                "max_workers": 4,
            },
        }
        try:
            return profiles[resolved_profile].copy()
        except KeyError as exc:
            raise ValueError(f"Perfil de desempenho inválido: {profile_name}") from exc

    @staticmethod
    @lru_cache(maxsize=1)
    def _has_gpu() -> bool:
        """Verifica e aloca memória CUDA usando a mesma biblioteca do Whisper."""
        try:
            ctranslate2 = importlib.import_module("ctranslate2")
            if ctranslate2.get_cuda_device_count() < 1:
                return False
            numpy = importlib.import_module("numpy")
            storage = ctranslate2.StorageView.from_array(numpy.zeros(1, dtype=numpy.float32))
            storage.to_device(ctranslate2.Device.cuda)
            return True
        except (ImportError, OSError, RuntimeError, ValueError, TypeError, AttributeError) as exc:
            logger.info("CUDA indisponível para o Whisper: %s", exc)
            return False
