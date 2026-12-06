"""Мониторинг здоровья сбора данных: сообщения о недоступных биржах и сбоях цикла."""
from __future__ import annotations


class HealthMonitor:
    def __init__(self, fail_threshold: int = 3, crash_cooldown_sec: float = 3600):
        self.fail_threshold = fail_threshold
        self.crash_cooldown = crash_cooldown_sec
        self._fails: dict[str, int] = {}
        self._down: set[str] = set()
        self._last_crash: float | None = None

    def update(self, names: list[str], failed: list[str]) -> list[str]:
        """Вызывать после каждого цикла. Возвращает сообщения о переходах «работает ⇄ недоступна»."""
        msgs = []
        for n in names:
            if n in failed:
                self._fails[n] = self._fails.get(n, 0) + 1
                if self._fails[n] >= self.fail_threshold and n not in self._down:
                    self._down.add(n)
                    msgs.append(f"⚠️ {n}: нет данных {self._fails[n]} цикла подряд. Сигналы с этой биржей приостановлены")
            else:
                if n in self._down:
                    self._down.discard(n)
                    msgs.append(f"✅ {n}: данные снова приходят")
                self._fails[n] = 0
        return msgs

    def crash(self, now: float, err: BaseException) -> str | None:
        """Сообщение о падении всего цикла; повторно — не чаще crash_cooldown."""
        if self._last_crash is not None and now - self._last_crash < self.crash_cooldown:
            return None
        self._last_crash = now
        return f"🔥 Сбой цикла сбора: {type(err).__name__}: {str(err)[:200]}"
