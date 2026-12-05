"""Verificação e aplicação de atualizações do repositório local."""

import copy
import logging
import os
import subprocess
import sys
import threading
import time
import uuid
from pathlib import Path
from typing import Any

from config import BASE_DIR

logger = logging.getLogger(__name__)


class UpdateError(RuntimeError):
    """Uma atualização não pôde ser aplicada com segurança."""


class UpdateService:
    def __init__(self, base_dir: Path = BASE_DIR, cache_seconds: int = 300) -> None:
        self.base_dir = base_dir
        self.cache_seconds = cache_seconds
        self.instance_id = uuid.uuid4().hex
        self._cache: dict[str, Any] | None = None
        self._checked_at = 0.0
        self._check_lock = threading.Lock()
        self._apply_lock = threading.Lock()
        self._restart_pending = False

    def _run(self, command: list[str], timeout: int) -> str:
        env = os.environ.copy()
        env["GIT_TERMINAL_PROMPT"] = "0"
        env["GCM_INTERACTIVE"] = "Never"
        result = subprocess.run(
            command, cwd=self.base_dir, env=env, capture_output=True,
            stdin=subprocess.DEVNULL, text=True, encoding="utf-8", errors="replace",
            timeout=timeout, check=True,
        )
        return result.stdout.strip()

    def _git(self, *args: str, timeout: int = 5) -> str:
        return self._run(["git", *args], timeout)

    def check_for_updates(self, fetch_remote: bool = True, force: bool = False) -> dict[str, Any]:
        with self._check_lock:
            now = time.monotonic()
            if fetch_remote and not force and self._cache is not None and now - self._checked_at < self.cache_seconds:
                return copy.deepcopy(self._cache)
            result = self._check(fetch_remote)
            if fetch_remote:
                self._cache = result
                self._checked_at = time.monotonic()
            return copy.deepcopy(result)

    def _check(self, fetch_remote: bool) -> dict[str, Any]:
        result: dict[str, Any] = {
            "update_available": False, "behind_count": 0, "local_commit": "",
            "remote_commit": "", "branch": "", "commits": [], "can_auto_update": False,
            "reason": "", "fetch_failed": False, "instance_id": self.instance_id,
        }
        if getattr(sys, "frozen", False):
            result["reason"] = "Atualizações por Git não estão disponíveis no executável; instale um novo pacote."
            return result
        try:
            root = Path(self._git("rev-parse", "--show-toplevel")).resolve()
            if root != self.base_dir.resolve():
                raise ValueError("O diretório do aplicativo não é a raiz do repositório.")
            result["local_commit"] = self._git("rev-parse", "--short=12", "HEAD")
            result["branch"] = self._git("symbolic-ref", "--quiet", "--short", "HEAD")
            try:
                upstream = self._git("rev-parse", "--abbrev-ref", "--symbolic-full-name", "@{u}")
                has_upstream = True
            except subprocess.CalledProcessError:
                upstream = "origin/main"
                has_upstream = False

            remote_reachable = True
            if fetch_remote:
                try:
                    self._git("fetch", "origin", timeout=5)
                except (OSError, subprocess.SubprocessError) as exc:
                    logger.info("Não foi possível consultar origin: %s", exc)
                    remote_reachable = False

            result["remote_commit"] = self._git("rev-parse", "--short=12", upstream)
            ahead, behind = map(int, self._git("rev-list", "--left-right", "--count", f"HEAD...{upstream}").split())
            result["behind_count"] = behind
            result["update_available"] = behind > 0
            if behind:
                result["commits"] = self._git("log", "-5", "--format=%s", f"HEAD..{upstream}").splitlines()
            dirty = bool(self._git("status", "--porcelain", "--untracked-files=no"))
            if not remote_reachable:
                result["fetch_failed"] = True
                result["reason"] = "Não foi possível consultar origin. Verifique a conexão e tente novamente."
            elif dirty:
                result["reason"] = "Há alterações locais em arquivos rastreados. Resolva-as antes de atualizar."
            elif ahead:
                result["reason"] = "A branch local tem commits próprios; a atualização não pode avançar automaticamente."
            elif not upstream.startswith("origin/") or (not has_upstream and result["branch"] != "main"):
                result["reason"] = "A branch não acompanha uma branch compatível de origin."
            else:
                result["can_auto_update"] = True
            result["_has_upstream"] = has_upstream
        except (OSError, subprocess.SubprocessError, ValueError) as exc:
            logger.info("Verificação de atualização indisponível: %s", exc)
            result["fetch_failed"] = True
            result["reason"] = "Não foi possível verificar o repositório Git ou sua branch remota."
        return result

    def apply_update(self) -> dict[str, Any]:
        if not self._apply_lock.acquire(blocking=False):
            raise UpdateError("Uma atualização já está em andamento.")
        changed = False
        pull_started = False
        try:
            if self._restart_pending:
                raise UpdateError("O servidor já está aguardando reinício.")
            status = self.check_for_updates(force=True)
            if not status["update_available"] or not status["can_auto_update"]:
                raise UpdateError(status["reason"] or "Não há atualização disponível para aplicar.")

            old_commit = self._git("rev-parse", "HEAD")
            pull = ["pull", "--ff-only"]
            if not status["_has_upstream"]:
                pull.extend(["origin", "main"])
            pull_started = True
            self._git(*pull, timeout=60)
            new_commit = self._git("rev-parse", "HEAD")
            changed = old_commit != new_commit
            if not changed:
                raise UpdateError("O repositório não avançou; verifique a branch remota.")
            requirements_changed = bool(
                self._git("diff", "--name-only", old_commit, new_commit, "--", "requirements.txt")
            )
            if requirements_changed:
                try:
                    self._run([sys.executable, "-m", "pip", "install", "-r", "requirements.txt"], 600)
                except (OSError, subprocess.SubprocessError) as exc:
                    logger.warning("Falha ao instalar dependências da atualização: %s", exc)
                    raise UpdateError(
                        "O código foi atualizado, mas a instalação das dependências falhou. "
                        "Execute python -m pip install -r requirements.txt e reinicie manualmente."
                    ) from exc
            self._restart_pending = True
            return {"instance_id": self.instance_id, "requirements_changed": requirements_changed}
        except (OSError, subprocess.SubprocessError, ValueError) as exc:
            logger.warning("Falha ao aplicar atualização: %s", exc)
            if changed or pull_started:
                raise UpdateError(
                    "O pull falhou ou foi interrompido; o código pode ter sido atualizado. "
                    "Confira o Git e as dependências antes de reiniciar manualmente."
                ) from exc
            raise UpdateError("Não foi possível atualizar com git pull --ff-only. Confira o Git e a conexão.") from exc
        finally:
            with self._check_lock:
                self._cache = None
            self._apply_lock.release()

    def restart(self) -> None:
        try:
            arguments = [sys.executable, *sys.argv]
            if os.name == "nt":
                arguments = [subprocess.list2cmdline([argument]) for argument in arguments]
            os.execv(sys.executable, arguments)
        except OSError:
            self._restart_pending = False
            logger.exception("Não foi possível reiniciar o servidor após a atualização.")

    def schedule_restart(self) -> None:
        timer = threading.Timer(1.0, self.restart)
        timer.daemon = True
        try:
            timer.start()
        except RuntimeError as exc:
            self._restart_pending = False
            raise UpdateError("O código foi atualizado, mas o reinício falhou. Reinicie o servidor manualmente.") from exc
